"""État persistant en SQLite.

Chaque vidéo avance dans une machine d'états :
    ajoutee -> telechargee -> transcrite -> selectionnee -> bornee -> titree
    -> decoupee -> en_revue
Chaque clip a son propre statut :
    candidat -> valide -> upload_en_cours -> programme
    candidat -> rejete (par l'utilisateur)
    candidat -> hors_duree (rejet automatique, raison dans reject_reason)
Une étape n'est marquée faite qu'une fois son résultat écrit : un crash
en cours d'étape la fait simplement rejouer au prochain `clipper run`.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

# Ordre des statuts d'une vidéo (pipeline).
VIDEO_STEPS = ["ajoutee", "telechargee", "transcrite", "selectionnee", "bornee", "titree",
               "decoupee", "en_revue"]

# Colonnes ajoutées après la phase 1 (migration automatique d'une base existante).
CLIP_COLUMNS = {
    "framing": "TEXT",          # cadrage vertical imposé : visage / flou / duo ; vide = automatique
    "frame_x": "REAL",          # centre horizontal imposé (0,3 gauche / 0,5 centre / 0,7 droite)
    "platforms_json": "TEXT",   # textes par plateforme : {tiktok|instagram|youtube: {text, hashtags}}
    "word_fix": "TEXT",         # mots du sous-titre corrigés sur ce clip (« faux = juste », une ligne par mot)
    "render_sig": "TEXT",       # rythme et logo du compte utilisés à la dernière découpe (cut.render_signature)
    "layout": "TEXT",           # cadrage réellement utilisé à la dernière découpe (affiché au client)
    "criteria_json": "TEXT",    # détail de la note : accroche, autonomie, chute, émotion, partage (+ bonus du son)
    "hook": "TEXT",             # texte d'accroche affiché 2-3 s au début (8 mots au plus) ; vide = aucun
    "compact": "INTEGER NOT NULL DEFAULT 0",   # 1 = fichier déjà recompressé (maintenance.compact)
    "expired": "INTEGER NOT NULL DEFAULT 0",   # 1 = fichier effacé au bout de sa durée de vie (maintenance.expire_clips)
    "auto_pub": "INTEGER NOT NULL DEFAULT 0",  # 1 = choisi par la publication automatique (envois espacés)
    "featured": "INTEGER NOT NULL DEFAULT 0",  # 1 = montré en exemple sur la page de vente
    "sub_pos": "TEXT",          # sous-titres : haut / milieu / bas (défaut) / aucun (cut.TEXT_POSITIONS)
    "title_pos": "TEXT",        # titre incrusté : haut / milieu / bas / aucun (défaut)
    "overlay_title": "TEXT",    # texte du titre incrusté
    "views": "INTEGER",         # vues YouTube (page Résultats), relevées par results.refresh
    "likes": "INTEGER",
    "comments": "INTEGER",
    "stats_at": "TEXT",         # date du dernier relevé (UTC)
    "titles_json": "TEXT",      # 3 propositions de titre
    "title": "TEXT",            # titre retenu (éditable)
    "description": "TEXT",
    "tags_json": "TEXT",
    "thumb_text": "TEXT",       # texte posé sur la miniature (3-4 mots)
    "clip_path": "TEXT",
    "cut_sig": "TEXT",          # bornes du fichier découpé : re-découpe si elles changent
    "frames_json": "TEXT",      # images candidates pour la miniature (+ netteté, visage)
    "thumb_frame": "INTEGER",   # index de l'image retenue
    "thumb_path": "TEXT",
    "thumb_sig": "TEXT",        # image + texte de la miniature générée
    "youtube_id": "TEXT",
    "publish_at": "TEXT",       # date de publication programmée (UTC, ISO)
    "uploaded_at": "TEXT",
    "queued_at": "TEXT",        # validation : ordre de la file de publication
    "thumb_done": "INTEGER NOT NULL DEFAULT 0",   # 1 envoyée, -1 refusée par YouTube
    "playlist_done": "INTEGER NOT NULL DEFAULT 0",
}

VIDEO_COLUMNS = {
    "user_id": "INTEGER",                        # propriétaire (NULL = administrateur)
    "format": "TEXT NOT NULL DEFAULT 'horizontal'",  # vertical | horizontal
    "paused": "TEXT",                            # traitement en pause (clé manquante ou épuisée) : raison
    "note": "TEXT",                              # explication affichée quand la vidéo n'a donné aucun clip
    "poster": "TEXT",                            # image d'aperçu tirée de la vidéo (accueil)
    "auto_retries": "INTEGER NOT NULL DEFAULT 0",  # relances automatiques après plusieurs échecs (maintenance.revive)
    "cancelled": "INTEGER NOT NULL DEFAULT 0",   # 1 = traitement annulé par l'utilisateur (« Reprendre » le relance)
    "timings": "TEXT",                           # JSON {étape: secondes} : temps passé à chaque étape (admin)
}

USER_COLUMNS = {
    "yt_channel": "TEXT",                        # nom de la chaîne YouTube connectée (offre Pro)
    "yt_since": "TEXT",                          # nouvelles vidéos clippées à partir de cette date (UTC)
    "yt_channel_id": "TEXT",                     # identifiant UC… (alertes YouTube en temps réel)
    "websub_until": "TEXT",                      # fin de l'abonnement aux alertes YouTube (UTC)
    "auto_pub": "INTEGER NOT NULL DEFAULT 0",    # offre Pro : nombre de meilleurs clips publiés tout seuls (0 = non)
    "credit_alert": "TEXT",                      # mois (AAAA-MM) de la dernière alerte « crédits bientôt épuisés »
    "ref_code": "TEXT",                          # code de parrainage personnel (lien /r/<code>)
    "referred_by": "INTEGER",                    # compte qui a parrainé ce client
    "founder": "INTEGER NOT NULL DEFAULT 0",     # tarif fondateur : % de remise à vie (0 = non)
    "activated_at": "TEXT",                      # premier abonnement actif (UTC)
    "referral_rewarded": "INTEGER NOT NULL DEFAULT 0",  # 1 = mois offerts du parrainage déjà donnés
    "affiliate_pct": "REAL NOT NULL DEFAULT 0",  # ambassadeur : commission en % (0 = non)
    "contest_alias": "TEXT",
    "payout_name": "TEXT",                       # ambassadeur : titulaire du compte bancaire
    "payout_iban": "TEXT",                       # ambassadeur : IBAN chiffré (ambassador.encrypt)
    "payout_set_at": "TEXT",                     # dernier CHANGEMENT d'IBAN (retraits suspendus quelques jours)
    "payout_ok": "INTEGER NOT NULL DEFAULT 0",   # 1 = coordonnées bancaires validées par l'administrateur
    "affiliate_since": "TEXT",                   # date où le compte est devenu ambassadeur (UTC)
    "caption_opts": "TEXT",                     # sous-titres : {"color", "size", "mask"} (captions.options)
    "trim_mode": "TEXT",                        # rythme : aucun / normal / serre (cut.TRIM_MODES)
    "word_fix": "TEXT",                         # dictionnaire personnel « mauvais = bon », une ligne par mot
    "caption_style": "TEXT",                     # style des sous-titres choisi (cut.CAPTION_STYLES)                     # pseudo public du concours de la semaine
}

AMB_APP_COLUMNS = {
    "account_id": "TEXT",                        # identifiant interne TikTok / YouTube (unicité du compte)
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    email           TEXT NOT NULL UNIQUE,
    pw_hash         TEXT NOT NULL,
    slug            TEXT NOT NULL,             -- préfixe aléatoire des identifiants de vidéo
    is_admin        INTEGER NOT NULL DEFAULT 0,
    plan            TEXT,                      -- essentiel | createur | pro
    billing         TEXT,                      -- month | year
    stripe_customer TEXT,
    stripe_sub      TEXT,
    sub_status      TEXT,                      -- statut Stripe : active, trialing, past_due, canceled…
    period_end      TEXT,                      -- fin de la période payée (UTC, ISO)
    cancel_at_end   INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS push_subs (
    endpoint    TEXT PRIMARY KEY,              -- adresse du service de notification de l'appareil
    user_id     INTEGER NOT NULL,
    p256dh      TEXT NOT NULL,
    auth        TEXT NOT NULL,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS support (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER,                       -- client (NULL = visiteur, repéré par guest)
    guest       TEXT,                          -- identifiant du visiteur (cookie)
    role        TEXT NOT NULL,                 -- user | assistant | admin
    content     TEXT NOT NULL,
    escalated   INTEGER NOT NULL DEFAULT 0,    -- 1 = transmis à l'équipe, en attente de réponse
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS support_owner ON support(user_id, guest);

CREATE TABLE IF NOT EXISTS rewards (           -- mois offerts (parrainage), crédités sur le compte Stripe
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL,              -- qui reçoit
    kind        TEXT NOT NULL,                 -- parrain | filleul
    other_id    INTEGER,                       -- l'autre compte du parrainage
    amount_eur  REAL NOT NULL,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS commissions (       -- ambassadeurs : une ligne par filleul abonné et par mois
    ambassador_id INTEGER NOT NULL,
    referee_id    INTEGER NOT NULL,
    month         TEXT NOT NULL,               -- AAAA-MM
    amount_eur    REAL NOT NULL,
    created_at    TEXT NOT NULL,
    PRIMARY KEY (ambassador_id, referee_id, month)
);

CREATE TABLE IF NOT EXISTS payouts (           -- commissions versées aux ambassadeurs
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    ambassador_id INTEGER NOT NULL,
    amount_eur    REAL NOT NULL,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ambassador_apps (   -- candidatures d'ambassadeur (robot : ambassador.py)
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL,
    platform    TEXT NOT NULL,                 -- tiktok | youtube
    handle      TEXT NOT NULL,                 -- pseudo TikTok, @chaîne ou UC… YouTube
    code        TEXT NOT NULL,                 -- code à mettre en bio (preuve que le compte est à lui)
    status      TEXT NOT NULL,                 -- code | verif | acceptee | refusee
    reason      TEXT,
    name        TEXT,
    followers   INTEGER,
    videos      INTEGER,
    checks      INTEGER NOT NULL DEFAULT 0,
    checks_day  TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS commission_lines (  -- ambassadeurs : une commission par paiement réel d'un filleul
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    ambassador_id  INTEGER NOT NULL,
    referee_id     INTEGER NOT NULL,
    invoice_id     TEXT NOT NULL UNIQUE,      -- facture Stripe payée (in_…) : jamais comptée deux fois
    paid_eur       REAL NOT NULL,             -- ce que le filleul a vraiment payé
    pct            REAL NOT NULL,
    amount_eur     REAL NOT NULL,             -- commission = paid_eur × pct
    paid_at        TEXT NOT NULL,             -- date du paiement (UTC) : départ du délai de sécurité
    status         TEXT NOT NULL DEFAULT 'ok', -- ok | annulee (paiement remboursé ou contesté)
    reason         TEXT,
    created_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS withdrawals (       -- retraits demandés par les ambassadeurs, validés par l'admin
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL,
    amount_eur  REAL NOT NULL,
    holder      TEXT,
    iban        TEXT,                          -- chiffré, copié au moment de la demande
    status      TEXT NOT NULL,                 -- demande | vire | refuse
    reason      TEXT,
    created_at  TEXT NOT NULL,
    done_at     TEXT
);
-- Un seul retrait en attente par ambassadeur, même si deux demandes arrivent en même temps.
CREATE UNIQUE INDEX IF NOT EXISTS one_pending_withdrawal ON withdrawals(user_id) WHERE status = 'demande';

CREATE TABLE IF NOT EXISTS contest_entries (   -- concours : clips inscrits (vidéo YouTube publique)
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id          INTEGER NOT NULL,
    clip_id          INTEGER NOT NULL,
    yt_video         TEXT NOT NULL,            -- identifiant de la vidéo YouTube
    url              TEXT NOT NULL,
    created_at       TEXT NOT NULL,
    week             TEXT NOT NULL,            -- semaine en cours de comptage (AAAA-Wnn)
    week_start_views INTEGER NOT NULL DEFAULT 0, -- vues au début de cette semaine (ou à l'inscription)
    views            INTEGER NOT NULL DEFAULT 0,
    likes            INTEGER NOT NULL DEFAULT 0,
    checked_at       TEXT,
    status           TEXT NOT NULL DEFAULT 'ok', -- ok | retire | retire_user | termine
    reason           TEXT
);
CREATE INDEX IF NOT EXISTS contest_entries_week ON contest_entries(status, week);

CREATE TABLE IF NOT EXISTS contest_weeks (     -- semaines de concours clôturées
    week       TEXT PRIMARY KEY,
    closed_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS contest_results (   -- classement figé d'une semaine (6 premiers)
    week        TEXT NOT NULL,
    pos         INTEGER NOT NULL,
    user_id     INTEGER NOT NULL,
    entry_id    INTEGER NOT NULL,
    alias       TEXT,
    title       TEXT,
    url         TEXT,
    score       INTEGER NOT NULL,              -- vues gagnées pendant la semaine
    flag        TEXT,                          -- alerte anti-triche pour l'administrateur
    status      TEXT NOT NULL,                 -- a_verifier | valide | envoye | disqualifie
    reason      TEXT,
    prize_label TEXT,
    prize_value REAL,
    prize_kind  TEXT,
    created_at  TEXT NOT NULL,
    decided_at  TEXT,
    PRIMARY KEY (week, pos)
);

CREATE TABLE IF NOT EXISTS posts (             -- suivi des publications faites à la main (lot 7)
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL,
    clip_id     INTEGER,                       -- clip publié (peut avoir été effacé depuis)
    clip_title  TEXT NOT NULL DEFAULT '',
    platform    TEXT NOT NULL,                 -- tiktok | instagram | youtube | facebook | autre
    account     TEXT NOT NULL DEFAULT '',      -- compte utilisé (@pseudo)
    posted_on   TEXT NOT NULL,                 -- AAAA-MM-JJ
    url         TEXT NOT NULL DEFAULT '',
    views       INTEGER NOT NULL DEFAULT 0,
    revenue     REAL NOT NULL DEFAULT 0,       -- revenus en euros, notés par le client
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS posts_user ON posts(user_id, posted_on);

CREATE TABLE IF NOT EXISTS reviews (           -- avis des clients (publiés après modération)
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL UNIQUE,       -- un avis par client (modifiable)
    rating      INTEGER NOT NULL,              -- 1 à 5 étoiles
    text        TEXT NOT NULL,
    name        TEXT NOT NULL,                 -- prénom affiché
    status      TEXT NOT NULL DEFAULT 'attente', -- attente | publie | masque
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS devices (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL,
    token_hash  TEXT NOT NULL,                 -- empreinte du cookie clipper_device
    label       TEXT,                          -- « iPhone · Safari »…
    created_at  TEXT NOT NULL,
    last_seen   TEXT NOT NULL,
    revoked_at  TEXT                           -- appareil remplacé (compte pour la limite de changements)
);
CREATE INDEX IF NOT EXISTS devices_user ON devices(user_id, token_hash);

CREATE TABLE IF NOT EXISTS sources (
    url        TEXT PRIMARY KEY,
    kind       TEXT NOT NULL,              -- video | playlist | chaine
    added_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS videos (
    id           TEXT PRIMARY KEY,         -- identifiant YouTube (11 caractères)
    url          TEXT NOT NULL,
    source_url   TEXT,
    title        TEXT,
    channel      TEXT,
    duration     REAL,
    upload_date  TEXT,
    status       TEXT NOT NULL DEFAULT 'ajoutee',
    error        TEXT,                     -- dernière erreur (NULL si OK)
    attempts     INTEGER NOT NULL DEFAULT 0,
    file_path    TEXT,
    meta_json    TEXT,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS transcripts (
    video_id    TEXT PRIMARY KEY REFERENCES videos(id),
    provider    TEXT NOT NULL,
    raw_path    TEXT NOT NULL,             -- réponse brute du fournisseur
    words_count INTEGER NOT NULL,
    speakers    INTEGER NOT NULL,
    language    TEXT,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS clips (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    video_id        TEXT NOT NULL REFERENCES videos(id),
    start           REAL NOT NULL,         -- secondes dans la vidéo source
    end             REAL NOT NULL,
    start_sentence  INTEGER,
    end_sentence    INTEGER,
    topic           TEXT NOT NULL,
    score           INTEGER NOT NULL,
    reason          TEXT,
    status          TEXT NOT NULL DEFAULT 'candidat',
    reject_reason   TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    UNIQUE (video_id, start, end)
);

CREATE TABLE IF NOT EXISTS quota_usage (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    day         TEXT NOT NULL,             -- jour du quota (heure du Pacifique, remise à zéro YouTube)
    units       INTEGER NOT NULL,
    operation   TEXT NOT NULL,
    clip_id     INTEGER,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS stats (
    clip_id         INTEGER NOT NULL REFERENCES clips(id),
    day_n           INTEGER NOT NULL,      -- 2 ou 7 jours après publication
    views           INTEGER,
    avg_view_s      REAL,                  -- durée moyenne de visionnage (s)
    avg_view_pct    REAL,                  -- pourcentage moyen regardé
    title           TEXT,
    score           INTEGER,
    fetched_at      TEXT NOT NULL,
    PRIMARY KEY (clip_id, day_n)
);

CREATE TABLE IF NOT EXISTS costs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    video_id    TEXT,
    service     TEXT NOT NULL,             -- deepgram | anthropic | ...
    step        TEXT NOT NULL,
    amount_usd  REAL NOT NULL,
    details     TEXT,
    created_at  TEXT NOT NULL
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class DB:
    def __init__(self, path: Path | str):
        self.conn = sqlite3.connect(str(path), timeout=30, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        for table, columns in (("clips", CLIP_COLUMNS), ("videos", VIDEO_COLUMNS),
                               ("users", USER_COLUMNS), ("ambassador_apps", AMB_APP_COLUMNS)):
            existing = {r["name"] for r in self.conn.execute(f"PRAGMA table_info({table})")}
            with self.conn:
                for name, decl in columns.items():
                    if name not in existing:
                        self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
        with self.conn:  # anciennes commissions « au mois » (avant le calcul par paiement réel)
            self.conn.execute(
                "INSERT OR IGNORE INTO commission_lines(ambassador_id, referee_id, invoice_id, paid_eur, pct, amount_eur,"
                " paid_at, created_at) SELECT ambassador_id, referee_id, 'mois:' || referee_id || ':' || month,"
                " amount_eur, 0, amount_eur, created_at, created_at FROM commissions")

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """Transaction : tout ou rien."""
        with self.conn:
            yield self.conn

    # --- Sources & vidéos --------------------------------------------------
    def add_source(self, url: str, kind: str) -> None:
        with self.tx() as c:
            c.execute("INSERT OR IGNORE INTO sources(url, kind, added_at) VALUES (?,?,?)",
                      (url, kind, now()))

    def add_video(self, video_id: str, url: str, source_url: str | None,
                  title: str | None = None, duration: float | None = None,
                  user_id: int | None = None, fmt: str = "horizontal") -> bool:
        """Ajoute une vidéo. Renvoie False si elle existait déjà (doublon ignoré)."""
        with self.tx() as c:
            cur = c.execute(
                "INSERT OR IGNORE INTO videos(id, url, source_url, title, duration, user_id, format,"
                " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (video_id, url, source_url, title, duration, user_id, fmt, now(), now()),
            )
            return cur.rowcount == 1

    def video(self, video_id: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM videos WHERE id=?", (video_id,)).fetchone()

    def videos(self, statuses: list[str] | None = None) -> list[sqlite3.Row]:
        if statuses:
            marks = ",".join("?" * len(statuses))
            return self.conn.execute(
                f"SELECT * FROM videos WHERE status IN ({marks}) ORDER BY created_at", statuses
            ).fetchall()
        return self.conn.execute("SELECT * FROM videos ORDER BY created_at").fetchall()

    def user_videos(self, user_id: int | None, admin: bool = False) -> list[sqlite3.Row]:
        """Vidéos d'un compte (l'administrateur voit aussi les vidéos d'avant les comptes)."""
        if admin:
            return self.conn.execute("SELECT * FROM videos WHERE user_id IS NULL OR user_id=?"
                                     " ORDER BY created_at", (user_id,)).fetchall()
        return self.conn.execute("SELECT * FROM videos WHERE user_id=? ORDER BY created_at",
                                 (user_id,)).fetchall()

    def update_video(self, video_id: str, **fields: Any) -> None:
        if "meta" in fields:
            fields["meta_json"] = json.dumps(fields.pop("meta"), ensure_ascii=False)
        fields["updated_at"] = now()
        cols = ", ".join(f"{k}=?" for k in fields)
        with self.tx() as c:
            c.execute(f"UPDATE videos SET {cols} WHERE id=?", (*fields.values(), video_id))

    def set_error(self, video_id: str, message: str) -> None:
        with self.tx() as c:
            c.execute("UPDATE videos SET error=?, attempts=attempts+1, updated_at=? WHERE id=?",
                      (message[:2000], now(), video_id))

    # --- Comptes -----------------------------------------------------------
    def user(self, user_id: int) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()

    def user_by_email(self, email: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM users WHERE email=?", (email.lower(),)).fetchone()

    def add_user(self, email: str, pw_hash: str, slug: str, is_admin: bool = False) -> int:
        with self.tx() as c:
            cur = c.execute("INSERT INTO users(email, pw_hash, slug, is_admin, created_at) VALUES (?,?,?,?,?)",
                            (email.lower(), pw_hash, slug, int(is_admin), now()))
            return int(cur.lastrowid)

    def update_user(self, user_id: int, **fields: Any) -> None:
        cols = ", ".join(f"{k}=?" for k in fields)
        with self.tx() as c:
            c.execute(f"UPDATE users SET {cols} WHERE id=?", (*fields.values(), user_id))

    def users(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM users ORDER BY id").fetchall()

    # --- Notifications -------------------------------------------------------
    def add_push_sub(self, user_id: int, endpoint: str, p256dh: str, auth: str) -> None:
        with self.tx() as c:
            c.execute("INSERT INTO push_subs(endpoint, user_id, p256dh, auth, created_at) VALUES (?,?,?,?,?)"
                      " ON CONFLICT(endpoint) DO UPDATE SET user_id=excluded.user_id, p256dh=excluded.p256dh,"
                      " auth=excluded.auth", (endpoint, user_id, p256dh, auth, now()))

    # --- Assistant (messages des clients) ------------------------------------------
    @staticmethod
    def _owner(user_id: int | None, guest: str | None) -> tuple[str, tuple]:
        if user_id is not None:
            return "user_id=?", (user_id,)
        return "user_id IS NULL AND guest=?", (guest or "",)

    def add_support_message(self, user_id: int | None, guest: str | None, role: str, content: str,
                            escalated: bool = False) -> None:
        with self.tx() as c:
            c.execute("INSERT INTO support(user_id, guest, role, content, escalated, created_at) VALUES (?,?,?,?,?,?)",
                      (user_id, None if user_id is not None else guest, role, content, int(escalated), now()))

    def support_messages(self, user_id: int | None, guest: str | None) -> list[sqlite3.Row]:
        where, args = self._owner(user_id, guest)
        return self.conn.execute(f"SELECT * FROM support WHERE {where} ORDER BY id", args).fetchall()

    def support_count(self, user_id: int | None, guest: str | None, since: str) -> int:
        where, args = self._owner(user_id, guest)
        return self.conn.execute(f"SELECT COUNT(*) FROM support WHERE {where} AND role='user' AND created_at>=?",
                                 (*args, since)).fetchone()[0]

    def close_support(self, user_id: int | None, guest: str | None) -> None:
        where, args = self._owner(user_id, guest)
        with self.tx() as c:
            c.execute(f"UPDATE support SET escalated=0 WHERE {where}", args)

    def support_threads(self) -> list[sqlite3.Row]:
        """Une ligne par conversation, la plus récente d'abord, avec le nombre de demandes en attente."""
        return self.conn.execute(
            "SELECT g.*, u.email, (SELECT content FROM support t WHERE t.id = g.last_id) AS last FROM"
            " (SELECT user_id, guest, MAX(id) AS last_id, MAX(created_at) AS last_at, COUNT(*) AS n,"
            "  SUM(escalated) AS pending FROM support GROUP BY user_id, guest) g"
            " LEFT JOIN users u ON u.id = g.user_id ORDER BY g.pending > 0 DESC, g.last_at DESC").fetchall()

    def push_subs(self, user_id: int) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM push_subs WHERE user_id=?", (user_id,)).fetchall()

    def delete_push_sub(self, endpoint: str) -> None:
        with self.tx() as c:
            c.execute("DELETE FROM push_subs WHERE endpoint=?", (endpoint,))

    # --- Transcriptions ----------------------------------------------------
    def transcript(self, video_id: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM transcripts WHERE video_id=?", (video_id,)).fetchone()

    def save_transcript(self, video_id: str, provider: str, raw_path: str,
                        words_count: int, speakers: int, language: str | None) -> None:
        with self.tx() as c:
            c.execute(
                "INSERT OR REPLACE INTO transcripts VALUES (?,?,?,?,?,?,?)",
                (video_id, provider, raw_path, words_count, speakers, language, now()),
            )
            c.execute("UPDATE videos SET status='transcrite', error=NULL, updated_at=? WHERE id=?",
                      (now(), video_id))

    # --- Clips -------------------------------------------------------------
    def save_candidates(self, video_id: str, candidates: list[dict[str, Any]]) -> int:
        """Enregistre les candidats et passe la vidéo en 'selectionnee' (atomique)."""
        inserted = 0
        with self.tx() as c:
            for cand in candidates:
                cur = c.execute(
                    "INSERT OR IGNORE INTO clips(video_id, start, end, start_sentence, end_sentence,"
                    " topic, score, reason, criteria_json, hook, created_at, updated_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (video_id, cand["start"], cand["end"], cand.get("start_sentence"),
                     cand.get("end_sentence"), cand["topic"], cand["score"], cand.get("reason"),
                     json.dumps(cand["criteria"], ensure_ascii=False) if cand.get("criteria") else None,
                     cand.get("hook"), now(), now()),
                )
                inserted += cur.rowcount
            c.execute("UPDATE videos SET status='selectionnee', error=NULL, updated_at=? WHERE id=?",
                      (now(), video_id))
        return inserted

    def clips(self, video_id: str, statuses: list[str] | None = None) -> list[sqlite3.Row]:
        sql, args = "SELECT * FROM clips WHERE video_id=?", [video_id]
        if statuses:
            sql += f" AND status IN ({','.join('?' * len(statuses))})"
            args += statuses
        return self.conn.execute(sql + " ORDER BY score DESC, start", args).fetchall()

    def clip(self, clip_id: int) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM clips WHERE id=?", (clip_id,)).fetchone()

    def clips_by_status(self, statuses: list[str]) -> list[sqlite3.Row]:
        marks = ",".join("?" * len(statuses))
        return self.conn.execute(
            f"SELECT * FROM clips WHERE status IN ({marks}) ORDER BY updated_at, id", statuses
        ).fetchall()

    def update_clip(self, clip_id: int, **fields: Any) -> None:
        for key in ("titles", "tags", "frames"):
            if key in fields:
                fields[f"{key}_json"] = json.dumps(fields.pop(key), ensure_ascii=False)
        fields["updated_at"] = now()
        cols = ", ".join(f"{k}=?" for k in fields)
        with self.tx() as c:
            c.execute(f"UPDATE clips SET {cols} WHERE id=?", (*fields.values(), clip_id))

    # --- Quota YouTube -----------------------------------------------------
    def quota_used(self, day: str) -> int:
        return self.conn.execute(
            "SELECT COALESCE(SUM(units), 0) FROM quota_usage WHERE day=?", (day,)
        ).fetchone()[0]

    def add_quota(self, day: str, units: int, operation: str, clip_id: int | None = None) -> None:
        with self.tx() as c:
            c.execute("INSERT INTO quota_usage(day, units, operation, clip_id, created_at)"
                      " VALUES (?,?,?,?,?)", (day, units, operation, clip_id, now()))

    # --- Statistiques ------------------------------------------------------
    def save_stat(self, clip_id: int, day_n: int, views: int | None, avg_view_s: float | None,
                  avg_view_pct: float | None, title: str | None, score: int | None) -> None:
        with self.tx() as c:
            c.execute("INSERT OR REPLACE INTO stats VALUES (?,?,?,?,?,?,?,?)",
                      (clip_id, day_n, views, avg_view_s, avg_view_pct, title, score, now()))

    def stat(self, clip_id: int, day_n: int) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM stats WHERE clip_id=? AND day_n=?",
                                 (clip_id, day_n)).fetchone()

    def all_stats(self) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT s.*, c.video_id, c.youtube_id, c.publish_at, c.topic FROM stats s"
            " JOIN clips c ON c.id = s.clip_id ORDER BY c.publish_at, s.day_n"
        ).fetchall()

    # --- Coûts -------------------------------------------------------------
    def add_cost(self, video_id: str | None, service: str, step: str,
                 amount_usd: float, details: dict | None = None) -> None:
        with self.tx() as c:
            c.execute(
                "INSERT INTO costs(video_id, service, step, amount_usd, details, created_at)"
                " VALUES (?,?,?,?,?,?)",
                (video_id, service, step, amount_usd,
                 json.dumps(details or {}, ensure_ascii=False), now()),
            )

    def cost_by_video(self) -> dict[str, float]:
        rows = self.conn.execute(
            "SELECT video_id, SUM(amount_usd) AS total FROM costs GROUP BY video_id"
        ).fetchall()
        return {r["video_id"]: r["total"] for r in rows}

    def total_cost(self) -> float:
        return self.conn.execute("SELECT COALESCE(SUM(amount_usd), 0) FROM costs").fetchone()[0]
