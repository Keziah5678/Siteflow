# Analyse de la vidéo modèle (motion design), image par image

Vidéo reçue le 02/01/2027 : 2 min 10 s, 1024 × 576, 30 images/s, son stéréo. Voix off, et texte animé qui suit la voix mot par mot.
Méthode : détection des changements de plan (ffmpeg, seuil 0,3), une planche par seconde, et 6 images par seconde autour de chaque raccord.
Changements de plan détectés (s) : 5,8 · 8,8 · 15,7 · 30,9 · 34,0 · 48,6 · 62,2 · 65,3 · 72,2 · 81,0 · 91,3 · 97,8 · 101,1 · 104,5 · 117,7 · 120,2.
Les autres changements sont des mouvements de caméra continus, sans coupe franche.

## 1. Règles qui reviennent tout le long

| Élément | Ce qu'on voit | Réglage relevé |
|---|---|---|
| **Texte = voix** | Chaque mot apparaît à l'instant où il est dit : flou → net, léger glissement vers le haut. | ≈ 0,2 s par mot, flou de départ ≈ 15 px, montée ≈ 30 px |
| **Mots-clés en couleur** | 1 à 3 mots par phrase : bleu roi sur fond clair, lavande sur fond sombre. Le reste est blanc ou bleu nuit. | 2 couleurs, jamais plus |
| **Entourage lumineux** | Un contour arrondi qui brille se dessine de gauche à droite autour du mot le plus important (« Claude ? », « importante », « mot »). | ≈ 0,4 s, accélération puis ralentissement |
| **Texte qui se replace** | Quand une ligne s'ajoute, le bloc entier remonte et rétrécit pour rester centré. | mouvement doux ≈ 0,3 s |
| **Sortie du texte** | La phrase se floute et s'efface, ou part avec la caméra. | ≈ 0,2 s |
| **Fonds « soie »** | Deux familles qui alternent : soie bleu roi / bleu nuit, et soie blanche / gris perle. Les plis bougent lentement. | change presque à chaque scène |
| **Caméra jamais immobile** | Lente poussée avant, dérive, parallaxe entre le premier plan et le fond. | +3 à 5 % de zoom par scène |
| **Objets en 3D** | Ordinateur, téléphone, fenêtres et écrans inclinés en perspective, qui arrivent en tournant avec un léger rebond. | 0,6 à 1 s, rebond ≈ 10 % |
| **Rythme** | Un plan toutes les 2 à 6 s, calé sur les phrases. La coupe tombe sur la fin d'un mot. | — |
| **Police** | Sans-serif de type SF Pro / Inter, demi-gras à gras, interlettrage un peu serré, centrée. | — |
| **Zones TikTok** | Le bas et la colonne de droite restent libres. | — |

## 2. Les raccords (transitions)

1. **Filé horizontal** (*whip pan*) : tout part sur le côté avec un flou de mouvement dans la direction du geste, et la scène suivante arrive du côté opposé. ≈ 6 à 8 images.
2. **Zoom « hyperespace »** : les images du décor s'étirent vers les bords avec un flou radial (0:01 – 0:02, 0:15).
3. **Plongée dans l'écran** : la caméra entre dans l'écran de l'ordinateur ou du téléphone, et l'interface devient le décor (0:16 → 0:18, 0:27).
4. **Fondu flou** : l'image se floute pendant que la suivante se précise (texte sur texte, 0:33).
5. **Objet qui traverse** : l'ordinateur ou le téléphone qui entre en tournant fait la coupe lui-même (0:15, 0:19).
6. **Recul qui révèle** (*pull back*) : le mur de toutes les scènes de la vidéo apparaît (1:39 – 1:42).

## 3. Déroulé, plan par plan

| Temps | Plan | Mouvement / effet | Texte |
|---|---|---|---|
| 0:00 – 0:01 | Couloir 3D tapissé d'images de la vidéo, ordinateur et objets qui flottent | Travelling avant rapide | « Comment créer une vidéo » |
| 0:01 – 0:05 | Même décor | Zoom hyperespace, le texte descend et se floute | « comme celle-ci, » |
| 0:05 – 0:06 | Soie bleue, images flottantes en profondeur | Mot seul en grand, puis « Claude ? » entouré de lumière | « avec Claude ? » |
| 0:06 – 0:08 | Ordinateur 3D avec une appli caméra, puis une appli de montage | Filé vers la gauche | « Sans caméra. Sans logiciel de montage. » |
| 0:09 – 0:15 | Couloir d'écrans qui défile de droite à gauche | Parallaxe rapide + pastille minuteur qui compte 0:52 → 1:59 puis « Fin de la vidéo » 1:58 | « On vous montre tout, en moins de deux minutes. » |
| 0:15 – 0:18 | Soie blanche, l'ordinateur tombe en tournant et se pose | Recherche tapée lettre par lettre, puis plongée dans l'écran | « Ouvrez Claude sur votre ordinateur. » |
| 0:18 – 0:22 | Soie bleue, téléphone qui glisse depuis la droite | Le clavier monte | « Ça marche aussi sur téléphone, et c'est tout aussi simple. » |
| 0:22 – 0:27 | Champ de message en bas, carrousel de miniatures au-dessus | Glissé horizontal, une miniature est glissée dans le champ | « D'abord, donnez-lui un modèle. Une vidéo dont vous aimez le mouvement. » |
| 0:27 – 0:31 | Champ de message sombre en très gros plan | Texte tapé avec curseur, caméra qui suit la ligne, puis recul ; texte sélectionné + « Copier » | (le message à envoyer) |
| 0:31 – 0:34 | Soie blanche | Empilement de lignes, entourage sur « importante », icône copier | « C'est la phrase la plus importante de cette vidéo. » |
| 0:34 – 0:36 | Bouton d'envoi | Clic, zoom sur le bouton | — |
| 0:36 – 0:41 | Ordinateur bleu, puis pile d'images éclatée en 3D | « 4 324 images extraites », la pile s'ouvre en éventail | « Claude ne regarde pas votre vidéo. Il la démonte. Image par image. » |
| 0:42 – 0:47 | Frise de montage : forme d'onde, tête de lecture, repères, blocs de mots | Repères posés sur les pics | « La vitesse de la caméra. Les raccords. L'instant précis où chaque mot arrive. » |
| 0:48 – 0:55 | Forme d'onde bleue, barre d'adresse, ordinateur | Plongée dans la barre de recherche, frappe | « Maintenant, la voix. Ouvrez ElevenLabs… » |
| 0:55 – 1:01 | Forme d'onde plein écran, puces « Victoria » / « Hugo » | L'onde grossit avec la voix | « Vous pouvez choisir toutes les voix que vous voulez… » |
| 1:02 – 1:06 | Soie blanche, champ de message | Frappe « Crée la vidéo. », clic, zoom sur le bouton | « Dernier message : » |
| 1:06 – 1:12 | Éditeur de code 3D, puis frise avec puces de mots et loupe | Les mots se posent sur l'onde, la loupe passe sur les raccords | « Il écrit les scènes. Il pose chaque mot sur la voix. Il vérifie chaque raccord. » |
| 1:12 – 1:20 | Lecteur vidéo, retour de 15 s, barre de lecture | Effet « rembobinage » | « Et voilà ce que ça donne. Il y a quinze secondes… » |
| 1:20 – 1:26 | Fond noir, bulle « … » | Bulle qui tape | « Maintenant, vous attendez ma prochaine phrase. » |
| 1:26 – 1:30 | Carte de quartier, épingle, fiche du commerce | Zoom sur la carte, l'épingle tombe | « Imaginez que je parle de votre commerce. » |
| 1:30 – 1:37 | Soie blanche | Le mot « parfaite » est de travers, puis corrigé (cadre de sélection + bulle « Le dernier mot est de travers. ») | « Soyons honnêtes : la première version ne sera pas parfaite. » |
| 1:37 – 1:42 | Soie bleue, puis mur de toutes les scènes | Flou, puis recul qui révèle le mur | « Et la vidéo que vous regardez depuis le début ? Faite exactement comme ça. » |
| 1:42 – 1:47 | Soie blanche, icônes d'applis | Icônes qui entrent l'une après l'autre | « Claude pour l'image. ElevenLabs pour la voix. » |
| 1:47 – 1:58 | Bouton à deux choix, site sur ordinateur, « −60 % » en verre 3D, calendrier, ordinateur + téléphone | Chiffres en verre qui tournent, date entourée | Offre et date limite |
| 1:58 – 2:08 | Écran de fin : logo, pastilles | Compte à rebours 0:08 → 0:01 en haut | « Vous savez tout. Enfin, presque. » |
| 2:08 – 2:10 | Fin TikTok | — | — |

## 4. Ce qui rend la vidéo efficace
- **La vidéo parle d'elle-même** : « une vidéo comme celle-ci », « la phrase la plus importante de cette vidéo », « le dernier mot est de travers ». Le spectateur reste pour voir le tour.
- **Une idée par plan**, dite et écrite en même temps : on comprend sans le son.
- **Mouvement continu** : pas une seule image figée, ce qui retient sur TikTok.
- **Accroche en moins d'1 s**, promesse de durée (« moins de deux minutes ») avec un minuteur à l'écran.

## 5. Adaptation pour Clipper (`video.html`)
Reprise des **techniques** (texte calé sur la voix, mots-clés en couleur, entourage lumineux, soie claire / sombre, objets 3D, filés, zooms, plongées, mot de travers corrigé), **pas** de la marque ni des visuels du modèle.
Identité Clipper : Nuit `#12052B`, violet `#7B2FF7` → magenta `#F107A3`, or `#FFC23D`, police Inter Display / Clipper Display, logo de l'appli.
Images : vraies images de clips faits par Clipper (`static/demo`) et miniature de la page d'accueil. Pas de chiffre inventé : le minuteur compte la vraie durée de la vidéo (0:49), et aucune promotion n'est annoncée.

### Version 2 (02/01/2027) : ton humain et familial
À la demande du propriétaire : Clipper n'est pas présenté comme « une IA ». Le texte tutoie et raconte une situation vécue (« Tu as filmé une heure hier soir ? Tes plus beaux moments sont dedans. ») et parle de ce qu'on y gagne : du temps « pour ceux que tu aimes ». Les étapes techniques sont devenues des mots simples : « Tes mots », « Tes plus beaux moments », « Le fou rire », « La phrase qui touche ». Voix masculine plus posée (Piper `fr_FR-tom-medium`, vitesse 0,95, pauses plus longues).

### Version 3 (02/01/2027) : vidéo promotionnelle (`sortie/clipper-promo-9x16.mp4`, 45 s)
Construite pour vendre l'abonnement :
1. le problème vécu (une heure filmée, des heures pour découper) ;
2. la démo en 5 plans (envoyer, recevoir ses clips, le meilleur gardé, bien cadré, partagé en un toucher) ;
3. les prix réels des 3 offres (19 / 49 / 99 € par mois, environ 30 / 100 / 250 clips) ;
4. l'offre fondateur réelle (−30 % à vie pour les 100 premiers abonnés, 13,30 € au lieu de 19 €) ;
5. l'absence d'engagement, pour lever la peur ;
6. l'appel à créer son compte, avec l'adresse et le rappel de l'offre.
Tout chiffre affiché vient de `config.yaml` et de la page de vente en ligne : si les prix ou l'offre fondateur changent, il faut modifier `script.json` et les scènes `prix`, `fondateur` et `fin` de `video.html`.
