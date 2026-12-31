# Audit de Clipper (31/12/2026)

Comparaison entre `CLIPPER_AMELIORATIONS.md` (écrit sans voir le code) et le code réel du dossier `clipper/`.
État : **fait** / **partiel** / **absent** / **non pertinent** (contraire à un choix déjà fait ou inutile ici).

## Architecture réelle

- Python 3.11+, FastAPI + Jinja2 + JS sans framework, SQLite en mode WAL, ffmpeg, OpenCV 4 (détection de visages Haar).
- Transcription : Deepgram Nova-3, avec les mots horodatés et les locuteurs.
- Choix des clips et titres : Claude (`claude-opus-5-5`), sorties JSON à schéma.
- En ligne sur Railway : 1 serveur, 3 ouvriers de fond, volume de 5 Go.
- Paiements Stripe (sans webhook), Web Push, e-mails Resend ou Gmail.
- Chaque vidéo passe par une machine d'états (`pipeline.py`) :
  `ajoutee → telechargee → transcrite → selectionnee → bornee → titree → decoupee → en_revue`.
  - Chaque étape écrit son résultat sur disque ou en base.
  - Les appels payants sont mis en cache **avant** le changement de statut.
- Détails complets dans `clipper/CLAUDE.md`.

## Commandes

```bash
cd clipper
python3 -m venv .venv && . .venv/bin/activate && pip install -e ".[dev]"
python -m pytest -q            # 241 tests, sans réseau
clipper review                 # interface locale http://127.0.0.1:8765
clipper serve                  # mode serveur (Railway)
```

## 2. Fiabilité

| Point | État | Détail |
|---|---|---|
| Étapes séparées avec cache | **fait** | Statuts + fichiers + cache disque des réponses Claude (`data/llm/`). Changer le texte ou la position des sous-titres ne relance que la découpe (`cut.clip_signature`). |
| Reprise après plantage | **fait** | La vidéo repart du dernier statut réussi. Au démarrage, le traitement reprend tout seul, et `maintenance.revive` relance les vidéos arrêtées. |
| File d'attente, progression | **partiel** | Ouvriers de fond et progression en 4 étapes. **Il manque un bouton « Annuler ».** |
| Contrôle à l'import (ffprobe) | **partiel** | Seule la durée est lue. **Pas de contrôle de la piste son, de la rotation ni des images par seconde variables** : risque de son décalé avec les vidéos de téléphone. |
| Messages d'erreur clairs | **fait** | Jamais de trace technique pour un client. L'erreur expliquée renvoie vers l'assistant ; l'admin voit le détail. |
| Nettoyage et place disque | **fait** | Ménage horaire, `ensure_space` avant chaque téléchargement, recompression des clips, clips gardés 2 jours hors offre Pro. |
| Sécurité ffmpeg et clés | **fait** | ffmpeg toujours appelé avec une liste d'arguments (aucun `shell=True`). Clés dans `.env` / `data/.env`, ignorés par git. |
| Journal par projet | **partiel** | Coût IA enregistré par vidéo (table `costs`), erreur enregistrée sur la vidéo. **Pas de durée par étape.** |

## 3. Choix des moments forts

| Point | État | Détail |
|---|---|---|
| Blocs avec chevauchement | **fait** | Blocs de 90 min avec 10 min de chevauchement (`chunk_ranges`). La plupart des vidéos tiennent en un seul bloc. |
| Numéros de phrases, temps calculés par le code | **fait** | `parse_candidates` → `bounds.snap`. |
| Classement global | **partiel** | Inutile sous 90 min (un seul bloc). Au-delà, les notes de blocs différents ne sont pas comparées entre elles. |
| Note par critères (accroche 30, autonomie 25…) | **partiel** | Une seule note de 0 à 100 avec des consignes. **Pas de détail par critère** visible dans l'interface. |
| Règles du prompt (accroche, chute, pas de « donc ») | **fait** | Dans `prompts/selection.md`. |
| JSON validé par schéma | **fait** | Sortie structurée à schéma, plus une solution de secours côté serveur en cas de refus. |
| Doublons | **fait** | Chevauchement maximum de 20 % (plus strict que les 50 % proposés). |
| Marges des coupes | **fait** | 0,3 s sans mordre sur le mot voisin, clip trop long raccourci phrase par phrase. |
| Signaux audio (rires, pics) | **partiel** | Utilisés seulement pour les vidéos sans paroles (`highlights.py`). |
| Texte d'accroche affiché au début | **partiel** | Un titre peut être affiché pendant tout le clip (`overlay_title`). **Pas de texte de 2-3 s généré par l'IA.** |
| Recherche libre, modes par type, apprentissage | **absent** | |

## 4. Sous-titres

| Point | État | Détail |
|---|---|---|
| Temps au mot près | **fait** | Mots horodatés par Deepgram. WhisperX n'est pas nécessaire. |
| ASS incrusté avec libass | **fait** | `cut.write_ass`. |
| 2 à 4 mots, mot prononcé en couleur | **fait** | Groupes de 3 mots, style karaoké avec le mot actif. |
| Pas de « le / de / à » isolé | **partiel** | Le découpage ne regarde pas encore la ponctuation ni les petits mots. |
| Zone sûre TikTok | **fait** | Marges qui évitent les boutons TikTok en vertical. |
| Police libre avec accents | **fait** | Inter, fournie avec le projet. |
| 5 styles | **fait** | classique, karaoké, jaune, néon, boîte. Position haut / milieu / bas. |
| Éditeur complet (police, couleur, contour) | **absent** | |
| Dictionnaire de noms propres | **absent** | Deepgram accepte des mots-clés : facile à ajouter. |
| Export `.srt`, gros mots, traduction | **absent** | |

## 5. Recadrage vertical

| Point | État | Détail |
|---|---|---|
| Changements de plan | **absent** | Un seul cadrage pour tout le clip. |
| Détection des visages | **partiel** | Haar d'OpenCV sur 7 images par clip, beaucoup moins fiable que MediaPipe. |
| Qui parle | **absent** | Les locuteurs Deepgram existent mais ne servent pas au cadrage. |
| Cadrage par cas | **partiel** | Visage (cadre 4:5 sur fond flou), écran ou jeu (image entière sur fond flou), source déjà verticale. **Pas d'écran partagé à 2 personnes ni de mode webcam + jeu.** |
| Lissage, correction manuelle | **absent** | Pas de mouvement de caméra, donc aucun tremblement, mais pas de suivi non plus. |
| Fond flou si doute | **fait** | Moins de 50 % d'images avec un visage → fond flou. |

## 6. Son, rythme, export

| Point | État | Détail |
|---|---|---|
| Silences raccourcis | **absent** | |
| Suppression des « euh » | **absent** | |
| −14 LUFS | **fait** | loudnorm en 2 passes, fondu audio. |
| Zoom sur les phrases clés | **absent** | |
| Musique, logo par client | **absent** | |
| Miniature nette | **fait** | Netteté + visages (`thumbs.py`). |
| Un seul encodage | **fait** | Découpe et sous-titres en un passage (la recompression des vieux clips est un 2ᵉ passage volontaire, pour la place). |

## 7. Écran de relecture

| Point | État | Détail |
|---|---|---|
| Grille classée avec note et raison | **fait** | Revue admin et galerie client. |
| Garder / jeter au téléphone | **fait** | Pour l'admin. Les clients téléchargent ou publient. |
| Ajuster en cliquant sur les mots | **partiel** | Boutons ±1 s seulement. |
| Corriger un mot du sous-titre | **absent** | |
| Changer style ou position sans relancer l'IA | **fait** | Seule la découpe est refaite. |
| Aperçu léger avant le rendu final | **non pertinent** | Les clips sont déjà rendus en tâche de fond. |
| ZIP + CSV | **partiel** | « Tout télécharger » existe, sans ZIP ni CSV. |

## 8. Volume et publication

| Point | État | Détail |
|---|---|---|
| Lot de vidéos | **fait** | Playlist ou chaîne pour l'admin, veille automatique des chaînes Pro. |
| Titres, descriptions, hashtags | **fait** | Pas encore par plateforme. |
| Suivi des vues | **fait** | YouTube seulement (page Résultats). |
| Calendrier avec écart | **fait** | Publication YouTube programmée, 3 h d'écart. |
| TikTok direct | **non pertinent pour l'instant** | Partage natif du téléphone (choix conforme au dossier). |
| Pas de robot navigateur | **fait** | |

## 9. Vente

| Point | État | Détail |
|---|---|---|
| Modèle choisi | **fait** | Site en ligne, 3 offres (19 / 49 / 99 €). |
| Essai gratuit avec filigrane | **non pertinent** | Choix du propriétaire : pas d'essai gratuit. |
| Limite par compte | **fait** | Heures et crédits par mois. |
| Stripe + webhook signé | **partiel** | Pas de webhook : vérification au retour + synchronisation horaire + rattrapage des paiements. Ça marche, avec jusqu'à 1 h de délai sur une annulation. Le webhook reste conseillé pour 1 000 clients. |
| Ambassadeurs, 2ᵉ mois offert | **fait** | Cas testés : auto-parrainage (même appareil), remboursement, commission annulée. |
| Suppression, RGPD, CGV, mentions légales | **fait** | À faire relire par un professionnel. |
| Mesure du parcours | **fait** | PostHog sans cookie. |

## 10. Droits

Fait : case « vidéo à moi / autorisé » obligatoire, l'import de fichier passe en premier, aucune promesse de gains.

## 11. Banc d'essai

**Absent.** La transcription (Deepgram) est bloquée depuis cet environnement de développement. Les vrais essais se font donc sur le site en ligne, avec des vidéos fournies par le propriétaire.

## Les 5 plus gros problèmes

1. **Recadrage** : un seul cadrage par clip, détection de visages faible, rien pour 2 personnes. C'est le défaut le plus visible.
2. **Import non contrôlé** : une vidéo de téléphone (images par seconde variables, rotation) ou sans son peut donner un son décalé ou une erreur vague.
3. **Pas de raccourcissement des silences** : les clips paraissent plus lents que ceux des concurrents.
4. **Relecture** : on ne peut ni corriger un mot du sous-titre ni régler une coupe en touchant un mot.
5. **Capacité** : 5 Go de disque et 3 ouvriers. Ça ne tiendra pas au-delà de quelques dizaines de clients actifs (voir le message précédent).

## Plan du lot 1 (fiabilité)

1. **Contrôle à l'import** avec ffprobe :
   - pas de piste son → « Cette vidéo n'a pas de son » ;
   - rotation des téléphones prise en compte ;
   - images par seconde variables → conversion en fréquence constante avant la découpe.
2. **Bouton « Annuler »** sur une vidéo en attente ou en cours.
3. **Journal par vidéo** : durée de chaque étape, coût, affichés à l'admin.
4. **Test réel** : une vidéo de téléphone et une vidéo de 2 h sur le site en ligne, avec un avant / après.
