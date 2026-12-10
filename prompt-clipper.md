# Prompt pour créer Clipper

Crée « Clipper », une application web SaaS française (aussi installable sur le téléphone comme une appli) qui transforme les vidéos longues d'un créateur en clips courts verticaux prêts à publier sur TikTok, YouTube Shorts et Instagram Reels, grâce à l'IA.

## Pour qui
Créateurs de contenu, podcasteurs, coachs, formateurs, entreprises : des gens qui ne sont pas techniciens et qui utilisent surtout leur iPhone. Tout doit être simple, en français, utilisable d'une main, sans jargon. Le client n'importe que des vidéos dont il détient les droits.

## Le parcours client
1. Le client choisit une vidéo depuis ses Photos ou ses Fichiers (bouton principal « Importer une vidéo »), ou colle un lien (Google Drive, Dropbox ; YouTube, TikTok, Instagram quand le serveur y a accès). Une case « cette vidéo est à moi / j'ai l'autorisation » est obligatoire pour un lien.
2. L'IA traite la vidéo, avec un avancement en 4 étapes visibles : Réception → Écoute → Choix des moments → Montage (« en général 3 à 10 min »). Une notification prévient quand c'est prêt.
3. Le client arrive sur une galerie de clips : chaque clip a sa vidéo, son titre, ses hashtags, une note de potentiel (🔥 pour les meilleurs) et un gros bouton « Publier » qui ouvre le partage natif du téléphone vers TikTok / YouTube / Instagram avec le fichier, plus des boutons Télécharger et Copier le titre.

## Le moteur (pipeline)
Machine d'états par vidéo : ajoutée → téléchargée → transcrite → sélectionnée → bornée → titrée → découpée → prête.
- Transcription mot à mot horodatée avec les locuteurs (Deepgram Nova-3).
- Sélection par Claude (API Anthropic) : il lit la transcription découpée en phrases numérotées et choisit 5 à 15 passages qui tiennent seuls et accrochent dès la première seconde, avec une note sur 100 et une raison. Il donne aussi un vrai titre à la vidéo quand c'est un fichier (« ScreenRecording… » est remplacé par un titre sur le contenu).
- Bornes calées sur les mots, avec une marge de 0,3 s qui ne coupe jamais un mot. Pas de chevauchement entre clips (moins de 20 %).
- Titres : 3 propositions accrocheuses par clip et des hashtags, sur le sujet du clip.
- Découpe ffmpeg : format vertical 9:16 recadré automatiquement sur le visage (détection de visages), son normalisé (loudnorm 2 passes, −14 LUFS), petits fondus, miniature.
- Sous-titres incrustés en gros, par groupes de 3 mots, avec 5 styles au choix dans le Compte : Classique (blanc contour noir), Karaoké (le mot prononcé passe en couleur), Jaune, Néon, Encadré.
- Vidéo sans clip possible (trop peu de paroles) : on l'explique en une phrase, elle n'est pas décomptée et peut être retirée.
- Règles : chaque étape est idempotente, un appel payant est mis en cache avant de changer le statut, une erreur sur une vidéo n'arrête pas les autres. Les prompts de l'IA vivent dans des fichiers séparés, jamais dans le code.

## Offres et paiement
- Trois formules sans engagement, prix TTC : Essentiel 19 €/mois (3 h de vidéo), Créateur 49 €/mois (10 h, « le plus choisi »), Pro 99 €/mois (25 h + publication directe sur sa chaîne YouTube). Annuel = 10 mois payés (2 mois offerts). Pas d'essai gratuit.
- Crédits : un clip coûte 250 crédits par tranche de 30 s (250 / 500 / 750 maximum). 1 h de vidéo = 5 000 crédits. Barème clair affiché sous les tarifs, alerte à 80 %.
- Paiement Stripe Checkout en abonnement, portail client Stripe pour changer d'offre ou résilier, synchronisation régulière sans webhook.
- Offre Pro : le client connecte sa chaîne YouTube (OAuth), publie un clip en un bouton (programmé, avec #Shorts) et peut faire publier automatiquement ses N meilleurs clips. Ses nouvelles vidéos YouTube sont détectées toutes seules (WebSub) et clippées.

## Comptes et sécurité
- Inscription par e-mail et mot de passe (hachage PBKDF2), blocage après 8 échecs en 15 min, session signée de 30 jours.
- Un abonnement = un seul appareil à la fois (téléphone OU ordinateur) : connexion depuis un autre appareil → « Utiliser Clipper sur cet appareil », l'ancien est déconnecté, 2 changements par mois au maximum.
- Mot de passe oublié via l'assistant ; l'administrateur crée un mot de passe provisoire.
- Chaque client ne voit que ses vidéos et ses clips. Suppression du compte (abonnement arrêté, fichiers effacés), changement de mot de passe.
- Pages légales : CGV, confidentialité (RGPD et mentions exigées par l'API YouTube), mentions légales.

## Assistant (seul contact client)
Un onglet « Aide » avec un assistant IA (Claude) qui connaît toute l'appli et le contexte du client (offre, crédits, vidéos et leur état). S'il ne peut pas répondre, il transmet à l'équipe : l'administrateur répond depuis une page Messages et le client est notifié. Jamais de message d'erreur technique pour le client : on explique le problème simplement, avec un lien « Contacter l'assistant ».

## Croissance
- Offre fondateur : −30 % à vie pour les 100 premiers abonnés (coupon Stripe), places restantes affichées.
- Parrainage : lien personnel ; quand un ami s'abonne, chacun a 1 mois offert (crédit sur la facture Stripe). Pas de parrainage de soi-même.
- Ambassadeurs : page publique, 25 % de commission pendant 12 mois sur chaque abonné amené, suivi et versements notés par l'administrateur.
- Vitrine : l'administrateur choisit de vrais clips montrés sur la page de vente.
- Avis clients demandés après 3 clips, publiés seulement après modération, jamais inventés.
- Concours de la semaine (activable d'un bouton, affiché « Prochainement » avant) : les 3 clips Clipper qui gagnent le plus de vues YouTube dans la semaine gagnent un lot (0 à 150 €). Anti-triche : vidéo publique de même durée que le clip, lien de parrainage dans la description, vidéo unique, abonnement actif, podium validé par l'administrateur.
- SEO : robots.txt, sitemap, aperçu de lien (Open Graph).

## Espace administrateur
Réglages (clés d'API, connexion YouTube, cookies YouTube puis proxy en secours si YouTube bloque le serveur), Messages (questions des clients, appareils, mots de passe), Résultats (abonnés, revenus mensuels, coûts, marge, croissance, avis, concours), notifications (nouveau client, problème, résumé du soir).

## Design
- Identité « Nuit & Néon » : fond nuit #12052B, dégradé violet électrique #7B2FF7 → magenta #F107A3 pour les boutons, or #FFC23D pour l'action principale, titres très gras (Inter Display Black).
- Mobile d'abord : barre d'onglets en bas sur téléphone (Accueil, Résultats, Aide, Compte), pastilles en haut sur ordinateur. Boutons d'au moins 44 px, contrastes lisibles, focus visible, respect de « réduire les animations ».
- Page de vente : titre fort (« Importez une vidéo. Récupérez vos meilleurs clips. »), un vrai clip en démonstration, comment ça marche en 3 étapes, atouts avec icônes, tarifs, questions fréquentes, appel final.
- Installable comme une appli (PWA) avec une page « Télécharger l'appli » (iPhone, Android, ordinateur), notifications push.

## Technique
Python, FastAPI, gabarits Jinja2, JavaScript simple sans framework, SQLite, ffmpeg, OpenCV, yt-dlp, Deepgram, API Anthropic (Claude), Stripe, API YouTube. Hébergement Railway (Docker, volume persistant), tâches de fond toutes les heures (traitement, synchronisation des abonnements, statistiques, ménage du disque). Code, commentaires et interface en français. Tests automatisés sans réseau pour chaque fonction (services externes simulés, découpe ffmpeg testée pour de vrai).
