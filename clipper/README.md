# Clipper

Clipper transforme des vidéos YouTube longues (podcasts, interviews, formations) en extraits horizontaux de 2 à 5 minutes, puis les publie en programmé sur une chaîne de clips.

Vous collez une URL. Clipper télécharge la vidéo, la transcrit et propose 5 à 15 clips notés, avec titres et miniatures. Vous validez en un clic, et les clips validés partent dans une file de publication programmée sur YouTube.

![Accueil](docs/accueil.png)
![Revue des clips](docs/revue.png)

---

## 📱 Version en ligne (utilisable depuis un téléphone)

Clipper peut tourner sur un serveur en ligne : vous l'ouvrez depuis le navigateur de votre téléphone, protégé par un mot de passe. Le serveur traite les vidéos, publie la file et relève les statistiques tout seul, toutes les heures.

**Coût** : environ 5 à 10 $ par mois chez Railway, en plus de Deepgram et Claude.

### Mettre en ligne (environ 10 minutes, faisable depuis le téléphone)
1. Créez un compte sur [railway.com](https://railway.com) avec **« Login with GitHub »**.
2. **New Project → Deploy from GitHub repo**, puis choisissez le dépôt **siteflow**.
3. Ouvrez le service créé, puis l'onglet **Settings** :
   - **Source → Branch** : `claude/clipper-youtube-shorts-wgse7z` ;
   - **Source → Root Directory** : `clipper` ;
   - **Networking → Generate Domain** : Railway vous donne une adresse du type `https://clipper-production-xxxx.up.railway.app`.
4. Onglet **Variables → New Variable** :
   - `CLIPPER_PASSWORD` = un mot de passe de votre choix (c'est lui qui protège votre interface).
5. Ajoutez un disque pour garder vos données : sur le projet, faites **clic droit (ou appui long) sur le service → Attach Volume**, avec le chemin de montage **`/data`**. Sans lui, tout serait effacé à chaque redémarrage.
6. Attendez que le déploiement passe au vert, puis ouvrez l'adresse du point 3 et connectez-vous avec votre mot de passe. Ajoutez la page à l'écran d'accueil du téléphone pour l'avoir comme une appli.

Ensuite, réglez les clés dans **Réglages** (voir partie 3), puis connectez YouTube (partie 4), avec **une seule différence** : au point 5, choisissez le type **Application Web** (et non « Application de bureau »). Dans **URI de redirection autorisés**, collez l'adresse affichée dans la page Réglages de Clipper (bouton **Copier**), du type `https://…up.railway.app/oauth/callback`.

### ⚠️ Si YouTube bloque le téléchargement depuis le serveur
YouTube refuse souvent les téléchargements venant de serveurs (message « Sign in to confirm you're not a bot »). La page **Réglages → Si YouTube bloque** propose trois solutions :
- **A. Envoyer le fichier vidéo directement** depuis l'accueil (bouton **Envoyer un fichier vidéo**). Cela marche toujours, puisque vous êtes propriétaire des vidéos : téléchargez-les depuis YouTube Studio.
- **B. Fournir un fichier `cookies.txt`** de votre compte YouTube.
- **C. Indiquer un proxy** résidentiel.

### Ce que le serveur fait seul, chaque heure
Il traite les vidéos en attente. Si l'option « publication automatique » est cochée dans Réglages, il envoie la file sur YouTube dans la limite du quota. Il relève les statistiques à J+2 et J+7. Enfin, il libère le disque : la vidéo source est effacée quand tous ses clips sont décidés, et un clip est effacé une fois programmé sur YouTube.

---

## 1. Installer sur un ordinateur (une seule fois)

### Récupérer Clipper
Sur GitHub, ouvrez la branche du projet, puis cliquez sur **Code → Download ZIP**. Décompressez le fichier, puis ouvrez le dossier `clipper`.

### macOS
1. Double-cliquez sur **`Installer Clipper.command`**.
   Si macOS refuse (« développeur non identifié ») : faites un clic droit sur le fichier, choisissez **Ouvrir**, puis confirmez **Ouvrir**.
2. Le script installe ce qui manque. S'il vous demande d'installer Python ou Homebrew, une page s'ouvre : suivez-la, puis relancez le fichier.
3. Le message « ✅ Installation terminée » apparaît à la fin.

### Windows
Double-cliquez sur **`Installer Clipper.bat`**. Il installe Python et ffmpeg avec winget si besoin.

## 2. Ouvrir Clipper
Double-cliquez sur **`Clipper.command`** (macOS) ou **`Clipper.bat`** (Windows). Clipper s'ouvre dans votre navigateur.
**Gardez la petite fenêtre noire ouverte** tant que vous utilisez Clipper : la fermer arrête l'outil.

## 3. Régler les clés (page « Réglages », en haut à droite)

| Service | Rôle | Où obtenir la clé |
|---|---|---|
| **Deepgram** | Transcription mot à mot, avec les locuteurs | [console.deepgram.com](https://console.deepgram.com) → *API Keys* → *Create a new API key* (crédits gratuits à l'inscription) |
| **Anthropic** | Choix des clips, titres, descriptions | [platform.claude.com](https://platform.claude.com) → *API Keys* → *Create Key*. Si vous utilisez déjà `ant auth login`, aucune clé n'est nécessaire. |

Collez chaque clé dans son champ, puis cliquez sur **Enregistrer**. Les clés sont écrites dans le fichier `.env` de votre ordinateur, et nulle part ailleurs.

## 4. Connecter YouTube (une seule fois, environ 15 minutes)

Clipper publie sur votre chaîne grâce à un « projet » Google qui vous appartient.

1. Ouvrez [console.cloud.google.com](https://console.cloud.google.com) avec le compte Google de la **chaîne de clips**.
2. En haut, cliquez sur le sélecteur de projet, puis **Nouveau projet**. Nommez-le « Clipper » et cliquez sur **Créer**.
3. Menu **API et services → Bibliothèque**. Cherchez puis **activez** ces deux API :
   - **YouTube Data API v3**
   - **YouTube Analytics API**
4. Menu **API et services → Écran de consentement OAuth** (ou **Google Auth Platform**) :
   - type d'utilisateur : **Externe** ;
   - nom de l'application : « Clipper », avec votre e-mail aux deux endroits demandés ;
   - dans **Audience** (ou **Utilisateurs test**), ajoutez votre adresse e-mail ;
   - passez ensuite le statut de publication sur **En production**. Sinon, l'autorisation expire tous les 7 jours. Google prévient que l'application n'est pas validée : c'est normal pour un outil personnel.
5. Menu **API et services → Identifiants → Créer des identifiants → ID client OAuth** :
   - type d'application : **Application de bureau**, nom : « Clipper » ;
   - cliquez sur **Créer**, puis **Télécharger le JSON**.
6. Dans Clipper, page **Réglages** :
   - section « Fichier d'accès Google » : choisissez le fichier JSON que vous venez de télécharger ;
   - cliquez sur **Connecter ma chaîne**. Une page Google s'ouvre : choisissez la chaîne de clips. Si Google affiche « Google n'a pas validé cette application », cliquez sur **Paramètres avancés → Accéder à Clipper**, puis cochez toutes les autorisations.

### ⚠️ Deux conditions côté YouTube, à faire en parallèle
- **Audit de l'API, indispensable pour publier en public.** YouTube bloque en privé les vidéos envoyées par un projet Google non audité. Demandez l'audit (gratuit) avec le formulaire [YouTube API Services – Audit and Quota Extension](https://support.google.com/youtube/contact/yt_api_form). Indiquez qu'il s'agit d'un outil interne qui publie vos propres contenus sur votre propre chaîne. Tant que l'audit n'est pas accepté, les clips arrivent bien sur YouTube, mais ils restent privés à la date programmée.
- **Miniatures personnalisées.** Votre chaîne doit être vérifiée par téléphone : [youtube.com/verify](https://www.youtube.com/verify). Sans cela, Clipper envoie quand même les vidéos ; YouTube garde alors sa miniature automatique.

---

## Utilisation au quotidien

1. **Ajouter** : collez une URL de vidéo, de playlist ou de chaîne dans la case de l'accueil, puis cliquez sur **Ajouter et traiter**. Comptez 3 à 10 minutes par heure de vidéo. Vous pouvez fermer l'onglet entre-temps (mais pas la fenêtre noire).
2. **Revoir** : cliquez sur **Revoir** à côté de la vidéo. Pour chaque clip :
   - regardez l'extrait ; choisissez l'un des 3 titres ou modifiez-le ;
   - cliquez sur une autre image pour changer la miniature, modifiez son texte si besoin ;
   - ajustez le début ou la fin seconde par seconde : le clip est re-découpé automatiquement ;
   - cliquez sur **Valider** ou **Rejeter**.

   Raccourcis clavier : `J`/`K` clip suivant/précédent · `V` valider · `X` rejeter · `A`/`Z` début −1 s/+1 s · `Q`/`S` fin −1 s/+1 s · `1` `2` `3` choisir un titre · `Espace` lecture.
3. **Publier** : sur l'accueil, cliquez sur **Envoyer la file**. Chaque clip part en **privé** avec une date de publication (par défaut un par jour à 18 h, heure de Paris), et c'est YouTube qui le rend public à l'heure prévue. Rien n'est jamais publié directement.
4. **Résultats** : 2 jours puis 7 jours après chaque publication, cliquez sur **Mettre à jour** pour relever les vues et la durée moyenne de visionnage. **Télécharger le CSV** les exporte (s'ouvre dans Excel ou Numbers).

### Quota YouTube
YouTube autorise 10 000 « unités » par jour. Un clip en consomme 1 650 (envoi 1 600 + miniature 50), ou 1 700 avec une playlist. Cela fait **6 clips par jour** au maximum, ou 5 avec une playlist. Clipper affiche le reste du jour. Quand le quota est atteint, il s'arrête sans rien perdre : les clips restants partent au prochain envoi. Le quota est remis à zéro chaque jour vers 9 h, heure de Paris.

### Coût indicatif (vidéo d'une heure)
| Poste | Estimation |
|---|---|
| Transcription Deepgram Nova-3 | ~0,26 $ |
| Choix des clips + titres (Claude Opus 5.5) | ~0,20 à 0,40 $ |

Le coût réel estimé s'affiche par vidéo et en cumul.

---

## Réglages avancés

Tout se règle dans **`config.yaml`**, commenté ligne par ligne : jours et heures de publication, playlist, durées, nombre de clips, marges, fondu, volume, style de miniature (police, couleurs, position)…
Les consignes données à Claude se trouvent dans **`prompts/selection.md`** (choix des clips) et **`prompts/titles.md`** (titres). Elles se modifient sans toucher au code.

### En ligne de commande (facultatif)
```bash
source .venv/bin/activate        # Windows : .venv\Scripts\activate
clipper add URL                  # ajoute une vidéo, playlist ou chaîne (doublons ignorés)
clipper run                      # traite tout ce qui est en attente (reprend après un crash)
clipper review                   # ouvre l'interface web
clipper publish [--limit N]      # envoie la file sur YouTube dans la limite du quota
clipper status [ID]              # état, coûts, quota ; détail des clips d'une vidéo
clipper stats [--csv fichier]    # relève les statistiques et exporte le CSV
```
Toutes les commandes peuvent être relancées sans risque : rien n'est téléchargé, transcrit, facturé ou publié deux fois. Si une vidéo échoue, les autres continuent. Les journaux sont dans `data/clipper.log`.

### Si YouTube bloque le téléchargement
Avec le message « Sign in to confirm you're not a bot », mettez `cookies_from_browser: chrome` (ou `firefox`, `safari`) dans `config.yaml`, puis mettez yt-dlp à jour : `.venv/bin/pip install -U yt-dlp`.

### Tests
```bash
.venv/bin/pip install -e ".[dev]" && .venv/bin/python -m pytest -q
```
Aucun appel réseau ni payant : les services externes sont simulés. La découpe ffmpeg est testée sur une vraie vidéo générée.

---
Police des miniatures : Inter Display Black (licence SIL OFL, voir `clipper/assets/fonts/OFL.txt`).
