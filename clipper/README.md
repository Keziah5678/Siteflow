# Clipper

Transforme des vidéos YouTube longues (podcasts, interviews, formations) en extraits horizontaux de 2 à 5 minutes, prêts à publier sur une chaîne de clips.

> État : **phase 1** (ingestion, transcription, sélection des candidats). La découpe, les miniatures, la revue, la publication et le suivi arrivent dans les phases 2 à 4.

## Installation pas à pas

### 1. Prérequis
- **Python 3.11 ou plus** : `python3 --version`
- **ffmpeg** : `brew install ffmpeg` (macOS), `sudo apt install ffmpeg` (Debian/Ubuntu), ou `winget install ffmpeg` (Windows)

### 2. Installer Clipper
```bash
cd clipper
python3 -m venv .venv
source .venv/bin/activate        # Windows : .venv\Scripts\activate
pip install -e ".[dev]"
```

### 3. Les clés
```bash
cp .env.example .env
```
- **Deepgram** : créez un compte sur https://console.deepgram.com, puis *API Keys → Create a new API key*. Copiez la clé dans `DEEPGRAM_API_KEY`. Les crédits offerts à l'inscription couvrent des dizaines d'heures d'audio.
- **Anthropic**, au choix :
  - le plus simple : `ant auth login` une fois (connexion par navigateur à votre compte Claude Console), sans clé à copier ;
  - ou une clé créée sur https://platform.claude.com, *API Keys*, à copier dans `ANTHROPIC_API_KEY`.
- **YouTube** : nécessaire seulement à partir de la phase 3. La procédure OAuth sera ajoutée ici.

### 4. Vérifier
```bash
python -m pytest -q      # tous les tests doivent passer (aucun appel réseau)
clipper --help
```

## Utilisation

```bash
clipper add "https://www.youtube.com/watch?v=XXXXXXXXXXX"   # une vidéo
clipper add "https://www.youtube.com/playlist?list=PL…"     # une playlist
clipper add "https://www.youtube.com/@MaChaine"             # toute une chaîne (onglet Vidéos)
clipper run          # télécharge, transcrit, sélectionne les candidats
clipper status       # état de chaque vidéo, coût estimé, cumul
clipper status ID    # détail des candidats d'une vidéo (note, bornes, sujet, raison)
```

- **Idempotent** : relancer `clipper add` ou `clipper run` ne refait jamais un téléchargement, une transcription ou un appel à Claude déjà faits.
- **Reprise** : après un crash ou un Ctrl+C, `clipper run` repart de la dernière étape terminée.
- **Isolation** : une vidéo en échec n'empêche pas les autres d'avancer. Après 3 échecs, elle est mise de côté (`clipper run --force` pour réessayer).
- Les logs sont affichés et enregistrés dans `data/clipper.log` (`-v` pour le détail).

### Si YouTube bloque le téléchargement
Avec le message « Sign in to confirm you're not a bot », indiquez votre navigateur dans `config.yaml` (`ingest.cookies_from_browser: chrome`), puis mettez yt-dlp à jour : `pip install -U yt-dlp`.

## Réglages
Tout est dans `config.yaml`, commenté ligne par ligne : modèle Claude, nombre de clips, durées, découpage des longues transcriptions, tarifs utilisés pour le coût estimé.

Les prompts sont dans `prompts/*.md`. Vous pouvez les modifier sans toucher au code : les critères de sélection se trouvent dans `prompts/selection.md`.

## Coût indicatif (vidéo d'une heure)
| Poste | Estimation |
|---|---|
| Transcription Deepgram Nova-3 | ~0,26 $ |
| Sélection Claude Opus 5.5 (~20 k jetons en entrée) | ~0,10 à 0,25 $ |

`clipper status` affiche le coût réel estimé par vidéo et le cumul.
