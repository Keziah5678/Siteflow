"""Avis des clients : demandés dans la galerie après quelques clips, publiés après modération.

Un avis par client (il peut le modifier : il repasse alors en attente). L'administrateur
publie ou masque chaque avis depuis la page Résultats ; seuls les avis publiés apparaissent
sur la page de vente, avec la mention exigée sur la vérification des avis (abonnés uniquement).
Jamais d'avis inventé : la section reste absente tant qu'aucun avis n'est publié.
"""

from __future__ import annotations

import re

from .db import DB, now

ASK_AFTER_CLIPS = 3


class ReviewError(ValueError):
    pass


def mine(db: DB, user_id: int):
    return db.conn.execute("SELECT * FROM reviews WHERE user_id=?", (user_id,)).fetchone()


def should_ask(db: DB, user) -> bool:
    """Proposer de laisser un avis : client (pas l'admin), au moins 3 clips, pas encore d'avis."""
    if user is None or user["is_admin"] or mine(db, user["id"]):
        return False
    n = db.conn.execute("SELECT COUNT(*) FROM clips c JOIN videos v ON v.id = c.video_id"
                        " WHERE v.user_id=? AND c.status != 'hors_duree'", (user["id"],)).fetchone()[0]
    return n >= ASK_AFTER_CLIPS


def save(db: DB, user, rating, text: str, name: str) -> None:
    try:
        rating = int(rating)
    except (TypeError, ValueError):
        raise ReviewError("Choisissez une note de 1 à 5 étoiles")
    if not 1 <= rating <= 5:
        raise ReviewError("Choisissez une note de 1 à 5 étoiles")
    text = re.sub(r"\s+", " ", (text or "").strip())
    name = re.sub(r"\s+", " ", (name or "").strip())
    if not 10 <= len(text) <= 400:
        raise ReviewError("Votre avis doit faire entre 10 et 400 caractères")
    if not 2 <= len(name) <= 30 or "@" in name:
        raise ReviewError("Indiquez un prénom (2 à 30 caractères)")
    with db.tx() as c:
        c.execute("INSERT INTO reviews(user_id, rating, text, name, status, created_at) VALUES (?,?,?,?, 'attente', ?)"
                  " ON CONFLICT(user_id) DO UPDATE SET rating=excluded.rating, text=excluded.text,"
                  " name=excluded.name, status='attente', created_at=excluded.created_at",
                  (user["id"], rating, text, name, now()))


def moderate(db: DB, review_id: int, status: str) -> None:
    if status not in ("publie", "masque", "attente"):
        raise ReviewError("Statut inconnu")
    with db.tx() as c:
        if not c.execute("UPDATE reviews SET status=? WHERE id=?", (status, review_id)).rowcount:
            raise ReviewError("Avis introuvable")


def published(db: DB, limit: int = 6) -> list:
    return db.conn.execute("SELECT * FROM reviews WHERE status='publie' ORDER BY rating DESC, id DESC LIMIT ?",
                           (limit,)).fetchall()


def all_reviews(db: DB) -> list:
    return db.conn.execute("SELECT r.*, u.email FROM reviews r JOIN users u ON u.id = r.user_id"
                           " ORDER BY r.status='attente' DESC, r.id DESC LIMIT 100").fetchall()


def summary(db: DB) -> dict:
    row = db.conn.execute("SELECT COUNT(*), AVG(rating) FROM reviews WHERE status='publie'").fetchone()
    return {"count": row[0], "average": round(row[1] or 0, 1)}
