"""État persistant en SQLite.

Chaque vidéo avance dans une machine d'états :
    ajoutee -> telechargee -> transcrite -> selectionnee
(les phases suivantes ajouteront decoupee / en_revue).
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
VIDEO_STEPS = ["ajoutee", "telechargee", "transcrite", "selectionnee"]

SCHEMA = """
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
        self.conn = sqlite3.connect(str(path), timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(SCHEMA)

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
                  title: str | None = None, duration: float | None = None) -> bool:
        """Ajoute une vidéo. Renvoie False si elle existait déjà (doublon ignoré)."""
        with self.tx() as c:
            cur = c.execute(
                "INSERT OR IGNORE INTO videos(id, url, source_url, title, duration, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?)",
                (video_id, url, source_url, title, duration, now(), now()),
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
                    " topic, score, reason, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (video_id, cand["start"], cand["end"], cand.get("start_sentence"),
                     cand.get("end_sentence"), cand["topic"], cand["score"], cand.get("reason"),
                     now(), now()),
                )
                inserted += cur.rowcount
            c.execute("UPDATE videos SET status='selectionnee', error=NULL, updated_at=? WHERE id=?",
                      (now(), video_id))
        return inserted

    def clips(self, video_id: str) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM clips WHERE video_id=? ORDER BY score DESC, start", (video_id,)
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
