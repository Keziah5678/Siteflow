# Prompt : site web de Clipper au design cinématographique animé

À coller dans une IA de création de site web (Claude, Lovable, Bolt, v0, Framer AI…).

---

Crée le site vitrine de « Clipper », une application française qui transforme les vidéos longues des créateurs (podcasts, interviews, face caméra, lives) en clips verticaux sous-titrés prêts à publier sur TikTok, YouTube Shorts et Instagram Reels, grâce à l'IA. Le site doit donner une impression haut de gamme, cinématographique et éditoriale, comme un film ou un magazine de luxe, et non comme un site de start-up classique. Tout le texte est en français.

## Direction artistique
- Ambiance : studio de création la nuit, calme et premium. Beaucoup d'espace vide, de grandes images plein écran, très peu d'éléments à la fois.
- Couleurs : fond presque noir #0B0614, texte blanc cassé #F4F1EC, gris chaud #A8A29E pour les textes secondaires, un seul accent lumineux or #FFC23D (boutons principaux, petits détails), et un léger reflet violet #7B2FF7 dans les dégradés de lumière. Pas de dégradés criards.
- Typographie : grands titres fins et élégants (une sans-serif fine comme « Inter Tight » en poids 200-300, ou une serif éditoriale comme « Fraunces » en léger), énormes sur ordinateur (8 à 12 vw), interlignage serré, lettres légèrement espacées. Petits sur-titres en capitales espacées (12 px, lettres espacées de 0,3 em). Texte courant en Inter 16-18 px.
- Images : grandes photos sombres et cinématographiques (studio de podcast avec micros et lumière chaude, créatrice qui se filme face caméra, écran de montage, téléphone tenu en main affichant un clip vertical, ville la nuit derrière une baie vitrée). Utilise des images libres de droits ou générées par IA que j'ai le droit d'utiliser, avec un léger voile sombre pour que le texte reste lisible.
- Détails : fines lignes de 1 px, coins peu arrondis (4-8 px), grain de film très léger sur les images, aucune ombre lourde.

## Animations (le cœur du site)
Animations fluides et lentes (0,8 à 1,6 s, courbe ease-out douce), pilotées par le défilement. Utilise GSAP + ScrollTrigger (ou Framer Motion) et Lenis pour un défilement doux.
1. Écran d'ouverture : le titre apparaît ligne par ligne, chaque ligne glisse de bas en haut derrière un masque. L'image de fond démarre légèrement zoomée (échelle 1,15) et dézoome lentement jusqu'à 1.
2. Héros épinglé : pendant le défilement, la section reste fixe ; l'image de fond zoome doucement, puis se fond en enchaîné vers une deuxième image, puis une troisième (studio → face caméra → téléphone avec le clip), comme une bande-annonce. Le texte change avec chaque image.
3. Texte vertical : sur le côté gauche, un grand mot écrit verticalement en lettres fines et transparentes (« CLIPPER » ou « CRÉER ») qui défile en parallaxe plus lentement que la page.
4. Révélation des images : chaque grande image apparaît par un rideau qui s'ouvre (clip-path de bas en haut) avec un léger dézoom.
5. Parallaxe : les images bougent un peu plus lentement que le texte ; les petites cartes un peu plus vite.
6. Téléphone : un téléphone en 3D légère qui tourne doucement de quelques degrés au défilement, et à l'intérieur un vrai clip vertical en lecture automatique (muet, en boucle) avec des sous-titres qui s'allument mot à mot.
7. Chiffres qui comptent jusqu'à leur valeur quand ils apparaissent.
8. Boutons : au survol, le fond or se remplit de gauche à droite et la flèche glisse ; curseur personnalisé discret (petit rond) sur ordinateur.
9. Menu : barre fine et transparente qui devient un peu opaque (flou d'arrière-plan) après le premier écran.
10. Accessibilité : si l'utilisateur a activé « réduire les animations », tout s'affiche directement sans mouvement. Images en chargement différé, site rapide sur téléphone.

## Structure de la page
1. Menu : logo « Clipper » à gauche ; Tarifs, Exemples, Aide, Connexion à droite ; bouton or « Commencer ».
2. Héros : sur-titre « CLIPS VERTICAUX PAR L'IA » ; titre « Vos vidéos, taillées dans la lumière. » (ou « Importez une vidéo. Récupérez vos meilleurs clips. ») ; sous-titre : « Clipper regarde votre vidéo, repère les moments les plus forts et vous rend des clips prêts à publier : cadrés en vertical, sous-titrés, avec leurs titres. » ; boutons « Commencer » (or) et « Voir les tarifs » (contour fin).
3. Séquence épinglée « Comment ça marche » en 3 temps, chaque temps avec sa grande image : 1. Importez votre vidéo depuis vos Photos ou un lien. 2. L'IA trouve les pépites, de 5 à 15 clips notés. 3. Publiez en un geste sur TikTok, YouTube ou Instagram.
4. « Des clips faits avec Clipper » : une rangée de vrais clips verticaux qui défilent horizontalement au scroll.
5. Atouts, en grille éditoriale (grands numéros fins 01 à 06) : format vertical 9:16 cadré sur le visage ; sous-titres incrustés en 5 styles (dont karaoké) ; 3 titres et des hashtags par clip ; meilleurs clips repérés 🔥 ; publication en un geste ; résultats et vues.
6. Chiffres : « 15 min de montage économisées par clip », « 3 à 10 min de traitement », « 3 réseaux en un geste ».
7. Tarifs, 3 cartes sombres à fine bordure, celle du milieu mise en avant par une lueur or : Essentiel 19 €/mois (3 h de vidéo), Créateur 49 €/mois (10 h, « le plus choisi »), Pro 99 €/mois (25 h et publication directe sur sa chaîne YouTube). Interrupteur Mensuel / Annuel (« 2 mois offerts »). Bandeau « Offre de lancement : −30 % à vie pour les 100 premiers abonnés ». Mention « Paiement sécurisé par Stripe, sans engagement ».
8. Questions fréquentes en accordéon fin.
9. Appel final plein écran sur une dernière grande image : « Prêt à publier plus, sans passer vos nuits au montage ? » avec le bouton « Créer mon compte ».
10. Pied de page sobre : Aide et contact, Concours, Ambassadeurs, Télécharger l'appli, CGV, Confidentialité, Mentions légales.

## Exigences
- Mobile d'abord : sur téléphone, les animations restent légères (pas de séquence épinglée trop longue), les titres passent à 44-56 px, les boutons font au moins 44 px de haut.
- Code propre et commenté, composants réutilisables, images optimisées (WebP/AVIF), bon score Lighthouse.
- Aucune marque, aucun logo ni aucune image d'un autre site : uniquement l'identité Clipper.
- Pas de faux avis ni de faux chiffres clients.
