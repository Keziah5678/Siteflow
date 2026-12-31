"""Tableau de suivi des publications (lot 7 du dossier d'améliorations).

Les clips publiés à la main sur TikTok, Instagram ou ailleurs ne remontent pas tout seuls (pas d'API
sans audit des plateformes) : le client note la plateforme, le compte, la date, les vues et les revenus.
Totaux par plateforme et par mois sur la page `/suivi`, export CSV.
"""

from __future__ import annotations

import re
from datetime import date

from .db import DB, now

PLATFORMS = {"tiktok": "TikTok", "instagram": "Instagram", "youtube": "YouTube", "facebook": "Facebook",
             "autre": "Autre"}
MAX_POSTS = 2000


class PostError(ValueError):
    """Saisie refusée : le message est affiché tel quel."""


def clean(body: dict) -> dict:
    platform = str(body.get("platform", ""))
    if platform not in PLATFORMS:
        raise PostError("Choisissez la plateforme")
    day = str(body.get("posted_on") or date.today().isoformat())
    try:
        date.fromisoformat(day)
    except ValueError:
        raise PostError("Date invalide")
    url = str(body.get("url") or "").strip()[:300]
    if url and not re.match(r"^https?://", url):
        raise PostError("Le lien doit commencer par https://")
    try:
        views = max(0, int(float(body.get("views") or 0)))
        revenue = max(0.0, round(float(str(body.get("revenue") or 0).replace(",", ".")), 2))
    except ValueError:
        raise PostError("Vues et revenus : des nombres seulement")
    return {"platform": platform, "posted_on": day, "url": url, "views": views, "revenue": revenue,
            "account": " ".join(str(body.get("account") or "").split())[:60]}


def add(db: DB, user_id: int, body: dict, is_admin: bool = False) -> int:
    data = clean(body)
    if db.conn.execute("SELECT COUNT(*) FROM posts WHERE user_id=?", (user_id,)).fetchone()[0] >= MAX_POSTS:
        raise PostError("Tableau plein : supprimez d'anciennes lignes")
    clip_id, title = body.get("clip_id"), ""
    if clip_id:
        row = db.conn.execute("SELECT c.id, c.title, c.topic FROM clips c JOIN videos v ON v.id = c.video_id "
                              "WHERE c.id = ? AND (v.user_id = ? OR (? AND v.user_id IS NULL))",
                              (int(clip_id), user_id, int(is_admin))).fetchone()
        if not row:
            raise PostError("Clip introuvable")
        clip_id, title = row["id"], row["title"] or row["topic"] or ""
    title = (str(body.get("clip_title") or "").strip() or title)[:120]
    with db.tx() as c:
        cur = c.execute("INSERT INTO posts(user_id, clip_id, clip_title, platform, account, posted_on, url, views,"
                        " revenue, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (user_id, clip_id or None, title, data["platform"], data["account"], data["posted_on"],
                         data["url"], data["views"], data["revenue"], now(), now()))
        return int(cur.lastrowid)


def update(db: DB, user_id: int, post_id: int, body: dict) -> None:
    row = db.conn.execute("SELECT * FROM posts WHERE id=? AND user_id=?", (post_id, user_id)).fetchone()
    if not row:
        raise PostError("Ligne introuvable")
    data = clean({**dict(row), **body})
    with db.tx() as c:
        c.execute("UPDATE posts SET platform=?, account=?, posted_on=?, url=?, views=?, revenue=?, updated_at=?"
                  " WHERE id=? AND user_id=?", (data["platform"], data["account"], data["posted_on"], data["url"],
                                                data["views"], data["revenue"], now(), post_id, user_id))


def delete(db: DB, user_id: int, post_id: int) -> None:
    with db.tx() as c:
        c.execute("DELETE FROM posts WHERE id=? AND user_id=?", (post_id, user_id))


def listing(db: DB, user_id: int) -> list[dict]:
    rows = db.conn.execute("SELECT * FROM posts WHERE user_id=? ORDER BY posted_on DESC, id DESC", (user_id,)).fetchall()
    return [{**dict(r), "platform_label": PLATFORMS.get(r["platform"], r["platform"])} for r in rows]


def totals(rows: list[dict]) -> dict:
    by_platform: dict[str, dict] = {}
    by_month: dict[str, dict] = {}
    for r in rows:
        for key, table in ((r["platform_label"], by_platform), (r["posted_on"][:7], by_month)):
            t = table.setdefault(key, {"posts": 0, "views": 0, "revenue": 0.0})
            t["posts"] += 1
            t["views"] += r["views"]
            t["revenue"] = round(t["revenue"] + r["revenue"], 2)
    return {"posts": len(rows), "views": sum(r["views"] for r in rows),
            "revenue": round(sum(r["revenue"] for r in rows), 2),
            "by_platform": dict(sorted(by_platform.items(), key=lambda kv: -kv[1]["views"])),
            "by_month": dict(sorted(by_month.items(), reverse=True)[:12])}
