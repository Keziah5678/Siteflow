# Clipper

## But
Transformer des vidéos YouTube longues (podcasts, interviews, formations) en clips horizontaux de 2 à 5 min, puis les publier en programmé sur une chaîne de clips. L'utilisateur colle une URL (vidéo, playlist ou chaîne), Clipper propose 5 à 15 candidats par vidéo (note, titre, miniature), l'utilisateur valide en un clic.

Projet autonome dans le dossier `clipper/` du dépôt Siteflow. Il ne partage rien avec l'application Next.js à la racine : les consignes de AGENTS.md sur Next.js ne s'appliquent pas ici.

## Stack
- Python ≥ 3.11, SQLite (état), Typer (CLI)
- yt-dlp (téléchargement), Deepgram Nova-3 (transcription au mot + locuteurs)
- API Anthropic, `claude-opus-5-5` : sélection et titres. Sorties JSON structurées, repli serveur en cas de refus (`fallbacks="default"`).
- ffmpeg (audio, découpe). À venir : FastAPI + Jinja (revue), Pillow (miniatures), API YouTube Data v3 (OAuth)
- Clés dans `.env`, réglages dans `config.yaml`, prompts dans `prompts/*.md`

## Commandes
```bash
cd clipper
python3 -m venv .venv && . .venv/bin/activate && pip install -e ".[dev]"
python -m pytest -q          # tests (aucun appel réseau)
clipper add URL              # vidéo, playlist ou chaîne ; doublons ignorés
clipper run [--video ID] [--force]
clipper status [ID]          # état, coût par vidéo et cumul ; détail des clips avec ID
clipper review | publish | stats   # phases 2, 3, 4
```

## Architecture
- `clipper/pipeline.py` : la machine d'états d'une vidéo, `ajoutee → telechargee → transcrite → selectionnee`. Le dictionnaire `STEPS` associe chaque statut à l'étape suivante.
- `ingest.py` (yt-dlp) · `transcript.py` (Deepgram, mots → phrases) · `selection.py` (prompt, blocs, parsing, fusion) · `db.py` (schéma + accès) · `config.py` · `cli.py` · `log.py`
- Données dans `data/` (ignoré par git) : `videos/`, `transcripts/` (réponse Deepgram brute), `selections/` (réponses Claude en cache), `clipper.db`, `clipper.log`.

## Conventions
- **Code, commentaires, logs et messages en français.** Les identifiants restent en anglais, les statuts en base en français sans accent.
- **Idempotence** : une étape vérifie ce qui existe déjà (statut en base, fichier en cache) avant de travailler. Un appel payant (Deepgram, Claude) est toujours mis en cache sur disque *avant* la mise à jour du statut. Une reprise après crash ne repaie donc rien.
- **Isolation** : une exception dans une étape est enregistrée sur la vidéo (`error`, `attempts`), puis on passe à la suivante. Seule une `ConfigError` arrête tout. Après `run.max_attempts` échecs, la vidéo est sautée (`--force` pour réessayer).
- **Bornes en numéros de phrase** : Claude rend `start_sentence` / `end_sentence`, convertis en secondes via la transcription. Un clip démarre et finit donc toujours sur une frontière de phrase.
- **Chevauchement** = intersection / durée du plus court. Il doit rester sous `selection.max_overlap` (0,2).
- Chaque coût passe par `db.add_cost` (tarifs dans `config.yaml > pricing`).
- Pas de dépendance sans raison claire. Les tests remplacent les appels réseau par des fonctions factices (`selection.call_claude`, `transcript.deepgram_request`, `ingest.download`).
- Un prompt ne vit jamais dans le code : il est lu dans `prompts/<nom>.md`. Les `{{variables}}` y sont rendues, et tout ce qui précède `===SYSTEM_END===` forme le prompt système.

## Avancement
- [x] Phase 1 : ingestion, transcription, sélection (en attente du test sur une vraie vidéo)
- [ ] Phase 2 : bornes (marge 0,3 s, 2 à 5 min), titres, découpe ffmpeg, miniatures, revue web
- [ ] Phase 3 : publication programmée et quota YouTube
- [ ] Phase 4 : suivi à 2 et 7 jours, export CSV
