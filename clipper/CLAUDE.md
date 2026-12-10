# Clipper

## But
Transformer des vidéos YouTube longues (podcasts, interviews, formations) en clips horizontaux de 2 à 5 min, puis les publier en programmé sur une chaîne de clips. L'utilisateur colle une URL (vidéo, playlist ou chaîne), Clipper propose 5 à 15 candidats par vidéo (note, 3 titres, miniature), l'utilisateur valide en un clic, et les clips validés partent dans une file de publication YouTube programmée.

L'utilisateur n'est pas développeur : **l'interface web est le parcours principal**. On l'ouvre par un double-clic sur `Clipper.command` / `Clipper.bat`, et les clés se règlent dans la page Réglages. La CLI reste disponible, mais elle est secondaire.

Projet autonome dans le dossier `clipper/` du dépôt Siteflow. Il ne partage rien avec l'application Next.js à la racine : les consignes de AGENTS.md sur Next.js ne s'appliquent pas ici.

## Stack
- Python ≥ 3.11, SQLite (état), Typer (CLI), FastAPI + Jinja2 + JS vanilla (interface locale)
- yt-dlp (téléchargement ≤ 1080p), Deepgram Nova-3 (mots horodatés + locuteurs)
- API Anthropic, `claude-opus-5-5`, effort `high` : sélection et titres. Sorties JSON structurées, repli serveur en cas de refus (`fallbacks="default"`).
- ffmpeg (découpe précise, loudnorm en 2 passes), OpenCV 4 (netteté + visages Haar ; **pas la v5**, qui a retiré Haar), Pillow (texte des miniatures, police Inter fournie dans `clipper/assets/fonts`)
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

## Mode serveur (Railway, `clipper serve`)
- Activé par `CLIPPER_SERVER=1` (posé dans le Dockerfile). Données dans `CLIPPER_DATA_DIR` (`/data`, volume persistant).
- `CLIPPER_PASSWORD` obligatoire : cookie signé HMAC valable 30 jours (`web/auth.py`, clé dans `CLIPPER_SECRET` ou `data/secret.key`). Seuls `/login`, `/healthz` et `/static/` sont publics.
- Les clés vont dans `data/.env` et les réglages modifiés depuis l'interface dans `data/overrides.yaml`, fusionné par-dessus `config.yaml` (`config.save_override`).
- OAuth YouTube : client Google de type **web** (`data/client_secret.json`), redirection `https://<domaine>/oauth/callback`, domaine pris dans `PUBLIC_URL`, puis `RAILWAY_PUBLIC_DOMAIN`, puis les en-têtes X-Forwarded.
- Planificateur : `maintenance.tick` toutes les `scheduler.interval_minutes` (60 par défaut). Il lance le pipeline, la publication si `publish.auto`, les stats et le ménage du disque (`maintenance.cleanup`).
- Contournements des blocages YouTube : envoi direct d'un fichier (`PUT /api/upload`, puis `ingest.register_file`, avec des ids `f…`), `data/cookies.txt`, `ingest.proxy` / `CLIPPER_PROXY`.
- YouTube bloque l'IP des serveurs Railway pour tous les clients yt-dlp (diagnostic du 06/12/2026) : seuls un proxy résidentiel, des cookies ou l'envoi direct du fichier marchent. Bouton « Tester le téléchargement » (`/api/settings/test-youtube`) ; diagnostic complet au démarrage avec la variable `CLIPPER_SELFTEST_URL` (`selftest.py`).
- Design : identité « Nuit & Néon » (bloc IDENTITÉ CLIPPER en fin de `static/style.css`) : Nuit Clipper `#12052B` (en-tête, barre d'onglets, offre populaire), dégradé violet électrique `#7B2FF7` → magenta `#F107A3` (boutons), Or Clipper `#FFC23D` (action principale, « coupe » en biais tirée du logo devant les titres et après le nom), titres en Inter Display Black (`static/fonts`, police « Clipper Display ») ; boutons ≥ 44 px, `:focus-visible`, `prefers-reduced-motion`, libellés ARIA.
- Sans proxy ni cookies en mode serveur, l'accueil met « Choisir une vidéo » (envoi de fichier) en action principale à la place du champ de lien (`links_ok`).
- Page `/aide/recuperer-video` : guide pour télécharger sa propre vidéo depuis YouTube Studio (pas de téléchargeur YouTube intégré : le serveur est bloqué, et Clipper ne traite que les contenus de l'utilisateur).
- Menu : pastilles en haut sur ordinateur, barre d'onglets fixe en bas sur téléphone (Accueil, Créateur, Aide, Réglages).
- Page `/createur` (mode « clipper autorisé ») : lien Google Drive / Dropbox (`ingest.direct_link`, `ingest.import_link`), case d'autorisation obligatoire, mention du créateur ajoutée à la description (`titles.credit_line`, `meta.credit`).
- Veille de chaîne (`watch.py`, Réglages → « Nouvelles vidéos automatiques ») : `maintenance.tick` lit les dernières vidéos de `watch.channel` publiées après `watch.since` (2 unités de quota). Si les liens YouTube sont bloqués (`links_ok` faux), la vidéo attend au statut `attente_fichier` et l'accueil propose « Envoyer le fichier » (`PUT /api/upload?attach=ID`, rattaché par `register_file(attach_to=…)`).
- Un ajustement ±1 s est refusé (409) si la source a déjà été effacée par le ménage.

## Version commerciale (comptes clients et abonnements)
- `accounts.py` : comptes (PBKDF2), compte `admin` créé au démarrage avec `CLIPPER_PASSWORD`, forfait en heures de vidéo par mois calendaire (`used_seconds`, `check_room`), préfixe d'identifiant `u<slug>-` par client (deux clients peuvent clipper la même vidéo).
- `billing.py` : Stripe sans webhook. Prix retrouvés ou créés par `lookup_key` (`clipper_<offre>_<month|year>`), Checkout en mode abonnement, confirmation au retour (`/compte?session=…`, vérifie `client_reference_id`), `sync_all` dans `maintenance.tick`, portail client (configuration créée au premier besoin, changement d'offre inclus). Clé `STRIPE_SECRET_KEY` saisie dans Réglages.
- Offres dans `config.yaml` → `plans` (prix TTC, heures/mois) ; formats dans `formats` (`Config.for_format` fusionne les réglages du format : durées, `captions`).
- Format vertical : `cut.video_filter` recadre en 9:16 sur la médiane des visages (`face_center`), sous-titres ASS incrustés par groupes de 3 mots (`caption_groups`, police Inter fournie, filtre `subtitles` = libass).
- Web : `/` = page de vente si déconnecté, tableau de bord sinon ; `/inscription`, `/login` (e-mail + mot de passe ; l'admin se connecte avec « admin »), `/compte`, `/cgv`. Chaque vidéo et chaque clip est filtré par propriétaire (`own_video`, `get_clip`) ; Réglages, publication YouTube, stats : administrateur seulement (`need_admin`). La file de publication ne prend que les clips de l'administrateur ; les clients téléchargent leurs clips.
- Un client colle un seul lien vidéo (pas de chaîne entière) ; le lien est lu pendant la requête pour afficher l'erreur tout de suite. Les liens Drive/Dropbox passent par `ingest.import_link`.
- **Version simple (10/12/2026)** : deux formules : `essentiel` (19 €/mois, 190 €/an, 3 h) et `clipper` affichée « Créateur » (49 €/mois, 490 €/an, 10 h). `/inscription` (choix de la formule et du paiement mensuel/annuel) crée le compte puis renvoie tout de suite vers Stripe Checkout ; retour sur `/bienvenue?session=…` → accueil. Un client reçoit toujours des clips verticaux (`pick_format`). Accueil client : un gros bouton « Importer une vidéo » (même chose pour l'admin, avec le choix du format), le lien en option repliée. Page vidéo client = galerie `clips.html` : « Publier » ouvre le partage natif du téléphone (Web Share avec le fichier, préparé au premier toucher pour iOS) vers TikTok / YouTube / Instagram ; boutons de secours qui téléchargent, copient titre + hashtags et ouvrent la page d'envoi de la plateforme. Menu client : Accueil, Aide, Compte (Créateur réservé à l'admin).
- **Crédits** (`accounts.clip_credits`, réglages `credits` de `config.yaml`) : un clip coûte 250 crédits par tranche de 30 s commencée (250 / 500 / 750, plafond à 1 min 30). Un abonnement donne `hours × credits.per_hour` (5 000/h, soit 10 clips d'environ 1 min par heure) : Essentiel 15 000, Créateur 50 000. `used_credits` compte les clips générés dans le mois (sauf `hors_duree`) ; `check_room` refuse un envoi s'il ne reste pas de quoi payer un clip, en plus de la limite d'heures. Barème affiché par `_credits.html` sous les offres.
- **Offre Pro** (`plans.pro`, `youtube: true`, 99 €/mois, 25 h) et page publique `/pro` (lien d'accès pour les professionnels). `accounts.has_youtube` : le client connecte SA chaîne (`/oauth/start` → jeton `data/youtube_tokens/<id>.json`, même client Google et même redirection que l'admin ; nom dans `users.yt_channel`, date de départ `users.yt_since`). Galerie : « Publier sur YouTube » (`POST /api/clip/{id}/youtube`) met le clip dans la file du client et lance `publish.publish(user_id=…)` : programmé 15 min plus tard (`publish.customer_lead_minutes`), description + `#Shorts` + hashtags (`publish.hashtags`), pas de miniature ni de playlist. `maintenance.pro_channels` (à chaque passage) : `watch.check_user` ajoute les nouvelles vidéos de la chaîne (sauf celles d'avant la connexion et les clips publiés par Clipper), puis envoie les files des clients. `publish.clips_of` / `queue(user_id)` séparent les clips de l'admin de ceux des clients (stats, planning, ménage : admin seulement ; les clients gardent leurs fichiers). Le quota YouTube (10 000 unités/jour, ~6 envois) est commun à tout le projet Google ; sans audit Google, les vidéos envoyées par l'API restent privées.
- **Robot de l'offre Pro** (`websub.py`) : à la connexion de la chaîne, Clipper s'abonne au hub WebSub de Google (`pubsubhubbub.appspot.com`, gratuit, sans quota) pour `channel_id` ; le hub vérifie `GET /websub/<uid>` (hub.challenge) puis envoie `POST /websub/<uid>` (Atom, signé HMAC avec `websub.secret`) à chaque vidéo publiée → `watch.add_channel_video` → pipeline lancé tout de suite si `links_ok`, sinon statut `attente_fichier` + notification « envoyez le fichier ». Bail de 10 jours renouvelé par `maintenance.pro_channels` (adresse publique : `PUBLIC_URL` ou `RAILWAY_PUBLIC_DOMAIN`). La lecture horaire `watch.check_user` reste en secours.
- **Notifications** (`notify.py`, Web Push VAPID avec `pywebpush`, clé dans `data/vapid_private.pem`, table `push_subs`) : bouton « Activer les notifications » dans Compte (`/api/push/key`, `/api/push/subscribe`, `/api/push/test`), `sw.js` affiche la notification et ouvre la page au toucher. `pipeline.process_video` envoie « ✅ N clip(s) prêt(s) ! » quand une vidéo arrive au statut final. Sur iPhone : seulement dans l'appli installée sur l'écran d'accueil (iOS 16.4+).
- **Page Résultats** (`/resultats`, onglet du menu pour tous ; `results.py`) : clips créés, vidéos importées, minutes de clips, crédits du mois, montage économisé (estimation `results.minutes_saved_per_clip`, 15 min par clip), clips créés par mois (6 mois, colonnes), et pour les clips publiés par Clipper sur YouTube (Pro ou admin) : vues, j'aime, commentaires et top 5 (colonnes `views`, `likes`, `comments`, `stats_at` des clips, `YouTube.video_stats`, 1 unité par lot de 50). Relevé toutes les 3 h par `maintenance.tick` (admin) et `pro_channels` (clients), et en tâche de fond à l'ouverture de la page si plus vieux qu'1 h. Les publications faites à la main (TikTok, Instagram) ne remontent pas.
- **Compte et légal (10/12/2026)** : `/confidentialite` (RGPD + mentions exigées par les services d'API YouTube : conditions YouTube, règle de confidentialité Google, lien de retrait d'accès), changer son mot de passe (`/api/account/password`), supprimer son compte (`/api/account/delete` : abonnement Stripe arrêté, `accounts.delete_account` efface vidéos, clips, fichiers, notifications, jeton YouTube). Connexion : 8 échecs en 15 min par IP ou par e-mail → blocage 15 min (`LOGIN_MAX_FAILURES`). Page d'erreur HTML (`erreur.html`) pour les pages ouvertes dans le navigateur, JSON pour l'interface. Aperçu de lien Open Graph (`static/og.png`, 1200×630).
- **Automatisations du business (10/12/2026, `automation.py`, `business.py`)** :
  - Vidéo prête (`pipeline._notify_ready` → `automation.on_video_ready`) : publication automatique Pro (`users.auto_pub` = 0 à 5 clips par vidéo, réglé dans Compte via `/api/account/auto-publish`). `publish.auto_queue` valide les N meilleurs candidats notés ≥ `publish.auto_min_score` (70) avec `clips.auto_pub=1`. `publish.publish` les espace de `publish.customer_spacing_hours` (3 h) après `last_customer_slot`. Ensuite : notification au client et `credits_check` (alerte à 80 % des crédits, une fois par mois, `users.credit_alert`).
  - Administrateur (notifications Web Push) : « 💶 Nouveau client ! » au retour de Stripe (`confirm_and_announce` dans `web/app.py`, seulement au passage inactif → actif), « ⚠️ Clipper est en pause » sur `ConfigError` dans `maintenance.tick`, résumé du soir à 21 h Paris (`daily_summary`). Limitation par clé dans `data/alerts.json` (`admin_alert`).
  - Tableau de bord business (page Résultats, admin seulement) : abonnés, MRR TTC/HT, ARR, coûts (table `costs` en $ × `business.usd_eur`, hébergement + proxy, frais Stripe estimés), marge, abonnés par offre, rentabilité par client, seuil de rentabilité. Réglages → « Business et essai gratuit » (`/api/settings/business`) : `business.hosting_eur`, `proxy_eur`, `vat_pct`, `billing.trial_days`.
  - Essai gratuit : `billing.trial_days` > 0 → `subscription_data.trial_period_days` au Checkout (premier abonnement seulement), mention au-dessus des offres (`_plans.html`, global `trial_days()`). Pendant l'essai, Stripe renvoie `trialing`, qui compte comme actif.
- Appli installable (PWA) : page publique `/telecharger` (étapes iPhone/Safari, Android, ordinateur ; section de l'appareil détecté en premier ; bouton « Installer » via `beforeinstallprompt`), `static/manifest.webmanifest`, icônes `static/icon-*.png`, service worker minimal sans cache servi à la racine (`/sw.js`).
- Limite connue : YouTube (et parfois TikTok) bloquent l'IP de Railway ; il faut un proxy résidentiel (Réglages → téléchargement) pour que les liens marchent en ligne.

## Avancement
- [x] Phase 1 : ingestion, transcription, sélection
- [x] Phase 2 : bornes, titres, découpe, miniatures, revue web
- [x] Phase 3 : publication programmée, quota
- [x] Phase 4 : suivi à J+2 / J+7, export CSV
- [x] Version en ligne (Dockerfile + railway.json ; l'étape apt/ffmpeg de l'image n'a pas pu être construite ici)
- [ ] Validation sur une vraie vidéo par l'utilisateur (tout n'a été testé ici qu'avec Deepgram, Claude et YouTube simulés)
