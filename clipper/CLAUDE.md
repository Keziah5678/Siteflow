# Clipper

## But
Transformer des vidéos YouTube longues (podcasts, interviews, formations) en clips horizontaux de 2 à 5 min, puis les publier en programmé sur une chaîne de clips. L'utilisateur colle une URL (vidéo, playlist ou chaîne), Clipper propose 5 à 15 candidats par vidéo (note, 3 titres, miniature), l'utilisateur valide en un clic, et les clips validés partent dans une file de publication YouTube programmée.

L'utilisateur n'est pas développeur : **l'interface web est le parcours principal**. On l'ouvre par un double-clic sur `Clipper.command` / `Clipper.bat`, et les clés se règlent dans la page Réglages. La CLI reste disponible, mais elle est secondaire.

Projet autonome dans le dossier `clipper/` du dépôt Siteflow. Il ne partage rien avec l'application Next.js à la racine : les consignes de AGENTS.md sur Next.js ne s'appliquent pas ici.

## Stack
- Python ≥ 3.11, SQLite (état), Typer (CLI), FastAPI + Jinja2 + JS vanilla (interface locale)
- yt-dlp (téléchargement ≤ 1080p), Deepgram Nova-3 (mots horodatés + locuteurs)
- API Anthropic, `claude-opus-5-5`, effort `high` : sélection et titres. Sorties JSON structurées, repli serveur en cas de refus (`fallbacks="default"`).
- ffmpeg (découpe précise, loudnorm en 2 passes), OpenCV 4 (netteté + visages Haar ; **pas la v5**, qui a retiré Haar), Pillow (texte des miniatures, police Inter fournie dans `assets/fonts`)
- YouTube Data API v3 + Analytics API v2 via OAuth (`google-api-python-client`)
- Clés dans `.env` (modifiables depuis la page Réglages), réglages dans `config.yaml`, prompts dans `prompts/*.md`

## Commandes
```bash
cd clipper
python3 -m venv .venv && . .venv/bin/activate && pip install -e ".[dev]"
python -m pytest -q          # tests, sans réseau ; la découpe ffmpeg est testée pour de vrai
clipper review               # interface web (http://127.0.0.1:8765)
clipper add URL | run [--video ID] [--force] | publish [--limit N] | status [ID] | stats [--csv F]
```

## Architecture
- `pipeline.py` : la machine d'états d'une vidéo, `ajoutee → telechargee → transcrite → selectionnee → bornee → titree → decoupee → en_revue`. Le dictionnaire `STEPS` associe chaque statut à sa fonction d'étape.
- Statuts de clip : `candidat → valide → upload_en_cours → programme`, ou `rejete` (par l'utilisateur), ou `hors_duree` (rejet automatique, raison dans `reject_reason`).
- Modules : `ingest` (yt-dlp) · `transcript` (Deepgram, mots → phrases) · `selection` (blocs, parsing, fusion) · `bounds` (marge, durée) · `titles` · `cut` · `thumbs` · `llm` (appels Claude + cache + coût) · `quota` · `youtube` (toute la surface de l'API Google) · `publish` · `stats` · `db` (schéma + migrations auto) · `web/` (app, jobs, templates, static).
- Données dans `data/` (ignoré par git) : `videos/`, `transcripts/`, `llm/` (réponses Claude en cache), `clips/`, `frames/`, `thumbs/`, `clipper.db`, `clipper.log`, `youtube_token.json`, `stats.csv`.

## Conventions
- **Code, commentaires, logs, interface en français.** Les identifiants restent en anglais, les statuts en base en français sans accent.
- **Idempotence** : une étape vérifie ce qui existe déjà (statut, fichier, signature des bornes `cut_sig` / `thumb_sig`) avant de travailler. Un appel payant est mis en cache sur disque *avant* la mise à jour du statut.
- **Isolation** : une exception dans une étape est enregistrée sur la vidéo (`error`, `attempts`), puis on passe à la suivante. Seule une `ConfigError` arrête tout.
- **Bornes** : Claude rend des numéros de phrase. `bounds.snap` cale les bornes sur les mots, avec une marge de 0,3 s qui ne mord jamais sur le mot voisin. Un ajustement manuel (±1 s) n'est plus recalé ; il relance la découpe en tâche de fond.
- **Chevauchement** = intersection / durée du plus court, à garder sous 0,2.
- **Publication** : toujours `privacyStatus=private` + `publishAt`, jamais public directement. Les unités de quota sont enregistrées *avant* chaque appel (table `quota_usage`, jour en heure du Pacifique). Sur `QuotaExceeded`, le reste du jour est marqué consommé et la file est conservée. Un clip `upload_en_cours` après un crash est recherché sur la chaîne par son titre, pour éviter un doublon.
- **Web** : une connexion SQLite par requête ou par tâche ; un seul ouvrier de fond (`web/jobs.py`) traite les travaux un par un.
- Les tests remplacent les services externes : `llm.call_claude`, `transcript.deepgram_request`, `ingest.download`, et une fausse classe YouTube passée en `yt_factory`.
- Un prompt ne vit jamais dans le code : `prompts/<nom>.md`, avec des `{{variables}}` ; ce qui précède `===SYSTEM_END===` forme le prompt système.
- Pas de dépendance sans raison claire.

## Avancement
- [x] Phase 1 : ingestion, transcription, sélection
- [x] Phase 2 : bornes, titres, découpe, miniatures, revue web
- [x] Phase 3 : publication programmée, quota
- [x] Phase 4 : suivi à J+2 / J+7, export CSV
- [ ] Validation sur une vraie vidéo par l'utilisateur (tout n'a été testé ici qu'avec Deepgram, Claude et YouTube simulés)
