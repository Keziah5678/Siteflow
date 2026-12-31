# Audit de Clipper (31/12/2026)

Comparaison entre `CLIPPER_AMELIORATIONS.md` (écrit sans voir le code) et le code réel du dossier `clipper/`.
État : **fait** / **partiel** / **absent** / **non pertinent** (contraire à un choix déjà fait ou inutile ici).

## Architecture réelle

- Python 3.11+, FastAPI + Jinja2 + JS sans framework, SQLite en mode WAL, ffmpeg, OpenCV 4 (détection de visages Haar).
- Transcription : Deepgram Nova-3, avec les mots horodatés et les locuteurs.
- Choix des clips et titres : Claude (`claude-opus-5-5`), sorties JSON à schéma.
- En ligne sur Railway : 1 serveur, 3 ouvriers de fond, volume de 5 Go.
- Paiements Stripe (synchronisation + webhook signé facultatif), Web Push, e-mails Resend ou Gmail.
- Chaque vidéo passe par une machine d'états (`pipeline.py`) :
  `ajoutee → telechargee → transcrite → selectionnee → bornee → titree → decoupee → en_revue`.
  - Chaque étape écrit son résultat sur disque ou en base.
  - Les appels payants sont mis en cache **avant** le changement de statut.
- Détails complets dans `clipper/CLAUDE.md`.

## Commandes

```bash
cd clipper
python3 -m venv .venv && . .venv/bin/activate && pip install -e ".[dev]"
python -m pytest -q            # 290 tests, sans réseau
python tools/banc_essai.py     # banc d'essai sur tests/videos/ (vraies clés)
clipper review                 # interface locale http://127.0.0.1:8765
clipper serve                  # mode serveur (Railway)
```

## 2. Fiabilité

| Point | État | Détail |
|---|---|---|
| Étapes séparées avec cache | **fait** | Statuts + fichiers + cache disque des réponses Claude (`data/llm/`). Changer le texte ou la position des sous-titres ne relance que la découpe (`cut.clip_signature`). |
| Reprise après plantage | **fait** | La vidéo repart du dernier statut réussi. Au démarrage, le traitement reprend tout seul, et `maintenance.revive` relance les vidéos arrêtées. |
| File d'attente, progression | **fait (lot 1)** | Ouvriers de fond, progression en 4 étapes, bouton « Annuler » / « Reprendre ». |
| Contrôle à l'import (ffprobe) | **fait (lot 1)** | Piste image, piste son (refus clair sans son), rotation, images par seconde variables → fréquence constante à la découpe. |
| Messages d'erreur clairs | **fait** | Jamais de trace technique pour un client. L'erreur expliquée renvoie vers l'assistant ; l'admin voit le détail. |
| Nettoyage et place disque | **fait** | Ménage horaire, `ensure_space` avant chaque téléchargement, recompression des clips, clips gardés 2 jours hors offre Pro. |
| Sécurité ffmpeg et clés | **fait** | ffmpeg toujours appelé avec une liste d'arguments (aucun `shell=True`). Clés dans `.env` / `data/.env`, ignorés par git. |
| Journal par projet | **fait (lot 1)** | Coût IA, erreur et temps de chaque étape, affichés à l'admin. |

## 3. Choix des moments forts

| Point | État | Détail |
|---|---|---|
| Blocs avec chevauchement | **fait** | Blocs de 90 min avec 10 min de chevauchement (`chunk_ranges`). La plupart des vidéos tiennent en un seul bloc. |
| Numéros de phrases, temps calculés par le code | **fait** | `parse_candidates` → `bounds.snap`. |
| Classement global | **fait (lot 2)** | Au-delà d'un bloc, une requête compare tous les candidats ensemble (`classement.md`). |
| Note par critères (accroche 30, autonomie 25…) | **fait (lot 2)** | Note = somme des 5 critères, détail « Pourquoi ce passage ? » sous chaque clip, présenté comme un classement et non une prédiction de vues. |
| Règles du prompt (accroche, chute, pas de « donc ») | **fait** | Dans `prompts/selection.md`. |
| JSON validé par schéma | **fait** | Sortie structurée à schéma, plus une solution de secours côté serveur en cas de refus. |
| Doublons | **fait** | Chevauchement maximum de 20 % (plus strict que les 50 % proposés). |
| Marges des coupes | **fait** | 0,3 s sans mordre sur le mot voisin, clip trop long raccourci phrase par phrase. |
| Signaux audio (rires, pics) | **fait (lot 2)** | Bonus de +1 à +5 points quand le son s'emballe dans le passage. |
| Texte d'accroche affiché au début | **fait (lot 2)** | 8 mots écrits par l'IA, 2,5 s en haut du clip, modifiable ou effaçable. |
| Recherche libre, modes par type, apprentissage | **fait (lot 2)** | « Un moment précis en tête ? », consignes par type de vidéo, exemples tirés des clips gardés / jetés du compte. |

## 4. Sous-titres

| Point | État | Détail |
|---|---|---|
| Temps au mot près | **fait** | Mots horodatés par Deepgram. WhisperX n'est pas nécessaire. |
| ASS incrusté avec libass | **fait** | `cut.write_ass`. |
| 2 à 4 mots, mot prononcé en couleur | **fait** | Groupes de 3 mots, style karaoké avec le mot actif. |
| Pas de « le / de / à » isolé | **fait (lot 3)** | Un petit mot passe au groupe suivant ; coupure sur la ponctuation et les pauses. |
| Zone sûre TikTok | **fait** | Marges qui évitent les boutons TikTok en vertical. |
| Police libre avec accents | **fait** | Inter, fournie avec le projet. |
| 5 styles | **fait** | classique, karaoké, jaune, néon, boîte. Position haut / milieu / bas. |
| Éditeur complet (police, couleur, contour) | **partiel (lot 3)** | Couleur et taille en plus des 5 styles. Pas de choix de police ni de contour (risque de clips illisibles). |
| Dictionnaire de noms propres | **fait (lot 3)** | « Mon dictionnaire » dans Compte, appliqué aux sous-titres et donné à Deepgram (`keyterm`). |
| Export `.srt`, gros mots, traduction | **fait sauf traduction (lot 3)** | Bouton « Sous-titres (.srt) », gros mots masqués en option. Traduction non faite (coût et qualité à valider). |

## 5. Recadrage vertical

| Point | État | Détail |
|---|---|---|
| Changements de plan | **fait (lot 4)** | Détection de scène ffmpeg (gratuite), cadre recalculé à chaque plan. PySceneDetect non ajouté. |
| Détection des visages | **partiel (lot 4)** | Haar d'OpenCV sur ~2 images par seconde et par plan (48 au plus). MediaPipe non ajouté (dépendance lourde) : à envisager si le banc d'essai montre des visages coupés. |
| Qui parle | **absent** | Les locuteurs Deepgram existent mais ne servent pas encore au cadrage (lèvres non analysées). |
| Cadrage par cas | **fait sauf webcam + jeu (lot 4)** | Une personne, deux personnes (écran partagé haut / bas), écran ou jeu (fond flou), source verticale. Pas de mode webcam + jeu. |
| Lissage, correction manuelle | **fait (lot 4)** | Cadre fixe dans un plan, coupe franche au changement, écart < 6 % ignoré. Choix manuel par clip (cadrage + gauche / centre / droite). |
| Fond flou si doute | **fait** | Moins de 50 % d'images avec un visage → fond flou. |

## 6. Son, rythme, export

| Point | État | Détail |
|---|---|---|
| Silences raccourcis | **fait (lot 5)** | Compte → Rythme : blancs > 0,6 s (ou > 0,35 s) raccourcis, sous-titres recalés. Désactivé par défaut. |
| Suppression des « euh » | **partiel (lot 5)** | Deepgram n'écrit pas les « euh » : le « rythme serré » coupe les blancs où ils se trouvent. |
| −14 LUFS | **fait** | loudnorm en 2 passes, fondu audio. |
| Zoom sur les phrases clés | **absent** | Non fait : effet à régler sur de vraies vidéos. |
| Musique, logo par client | **logo fait (lot 5)** | Logo en haut à droite. Pas de musique (droits). |
| Miniature nette | **fait** | Netteté + visages (`thumbs.py`). |
| Un seul encodage | **fait** | Découpe et sous-titres en un passage (la recompression des vieux clips est un 2ᵉ passage volontaire, pour la place). |

## 7. Écran de relecture

| Point | État | Détail |
|---|---|---|
| Grille classée avec note et raison | **fait** | Revue admin et galerie client. |
| Garder / jeter au téléphone | **fait** | Pour l'admin. Les clients téléchargent ou publient. |
| Ajuster en cliquant sur les mots | **fait (lot 6)** | « Régler sur les mots » : début ou fin, puis toucher un mot. |
| Corriger un mot du sous-titre | **fait (lot 6)** | « faux = juste » pour ce clip seulement. |
| Changer style ou position sans relancer l'IA | **fait** | Seule la découpe est refaite. |
| Aperçu léger avant le rendu final | **non pertinent** | Les clips sont déjà rendus en tâche de fond. |
| ZIP + CSV | **fait (lot 6)** | « Tout en ZIP » avec `clips.csv` (titres, descriptions, hashtags). |

## 8. Volume et publication

| Point | État | Détail |
|---|---|---|
| Lot de vidéos | **fait** | Playlist ou chaîne pour l'admin, veille des chaînes Pro, plusieurs fichiers d'un coup (lot 7). |
| Titres, descriptions, hashtags | **fait (lot 7)** | Textes et 3 à 5 hashtags pour TikTok, Instagram et YouTube Shorts. |
| Suivi des vues | **fait (lot 7)** | YouTube automatique ; tableau `/suivi` rempli à la main pour les autres plateformes (vues, revenus). |
| Calendrier avec écart | **fait (lot 7)** | Programmée, 20 h au moins entre deux clips d'une même vidéo (admin). |
| TikTok direct | **non pertinent pour l'instant** | Partage natif du téléphone (choix conforme au dossier). |
| Pas de robot navigateur | **fait** | |

## 9. Vente

| Point | État | Détail |
|---|---|---|
| Modèle choisi | **fait** | Site en ligne, 3 offres (19 / 49 / 99 €). |
| Essai gratuit avec filigrane | **non pertinent** | Choix du propriétaire : pas d'essai gratuit. |
| Limite par compte | **fait** | Heures et crédits par mois. |
| Stripe + webhook signé | **fait (lot 8)** | Webhook signé, idempotent, testé (paiement réussi / échoué, annulation, remboursement, doublon). À activer dans Réglages → Stripe (secret `whsec_…`). |
| Ambassadeurs, 2ᵉ mois offert | **fait** | Cas testés : auto-parrainage (même appareil), remboursement, commission annulée. |
| Suppression, RGPD, CGV, mentions légales | **fait** | À faire relire par un professionnel. |
| Mesure du parcours | **fait** | PostHog sans cookie. |

## 10. Droits

Fait : case « vidéo à moi / autorisé » obligatoire pour les liens, mention sous chaque bouton d'import de fichier (un seul toucher gardé sur iPhone), l'import de fichier passe en premier, aucune promesse de gains, accroche et textes ajoutés au clip (apport original).

## 11. Banc d'essai

**Fait (script).** `tools/banc_essai.py` passe chaque vidéo de `tests/videos/` (non versionné) par tout le pipeline dans un dossier séparé et écrit `banc_essai/<date>/rapport.csv` : minutes de traitement par heure de vidéo, clips, cadrages, décalage des sous-titres, part de visages coupés, coût IA, colonne « publiable sans retouche » à remplir. Il demande les vraies clés et 5 extraits autorisés : il ne peut pas tourner depuis l'environnement de développement (Deepgram bloqué).

## Ce qui reste (après les lots 1 à 8)

1. **Essais réels** : une vidéo de téléphone d'environ 10 min et une vidéo de 2 h sur le site en ligne, puis le banc d'essai avec 5 extraits (1, 2 et 3 personnes, jeu avec webcam, téléphone).
2. **Capacité** : 5 Go de disque et 3 ouvriers (offre Pro de Railway pour plus de disque).
3. **Cadrage** : « qui parle » et le mode webcam + jeu ; MediaPipe si le banc d'essai montre des visages coupés.
4. **Non faits volontairement** : musique (droits), zoom sur les phrases clés et réduction de bruit (à régler sur de vraies vidéos), traduction, aperçu 540 × 960, publication TikTok automatique (audit TikTok nécessaire), essai gratuit (choix du propriétaire).
5. **Administratif** : DNS du domaine, domaine Resend, SIRET, relecture des CGV.
