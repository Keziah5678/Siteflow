"""Concours de la semaine : les 3 clips Clipper qui font le plus de vues gagnent un lot.

Fonctionnement
- Semaine du lundi 0 h au dimanche 24 h (heure de Paris), clé « 2026-W50 ».
- Un abonné inscrit un de SES clips publié sur YouTube (Shorts) : lien + pseudo public.
- Score d'un clip pour une semaine = vues gagnées pendant cette semaine (relevé au début, relevé
  à la fin). Classement par participant : son meilleur clip. Un clip concourt `entry_weeks` semaines.
- Le lundi, `close_due` (dans `maintenance.tick`) fige le classement de la semaine passée dans
  `contest_results` (6 premiers) ; l'administrateur vérifie le podium sur /concours puis valide,
  ou disqualifie (le suivant monte). Validation : crédit Stripe automatique pour les lots
  « mois » et « credit », message dans la conversation de l'assistant pour une carte cadeau.

Sécurité (anti-triche)
- Abonnement actif obligatoire (vérifié à l'inscription et à la clôture), administrateur exclu.
- Le clip doit appartenir au compte et la vidéo YouTube doit : être publique, avoir la même
  durée que le clip (± `duration_tolerance_s`), être publiée après la création du clip, et
  contenir dans sa description le lien de parrainage du participant (preuve que la vidéo est
  à lui ; c'est aussi de la publicité pour Clipper). Revérifié à chaque relevé : une vidéo
  retirée, passée en privé ou dont la description a changé quitte le concours.
- Une vidéo YouTube ne peut être inscrite qu'une fois (tous comptes confondus), un clip une fois,
  `max_entries` clips actifs par participant.
- Vues suspectes (beaucoup de vues, presque aucun j'aime) signalées à l'administrateur.
  Rien n'est versé sans sa validation.

Vues lues avec l'API YouTube Data (videos.list, 1 unité par lot de 50) : chaîne de
l'administrateur connectée, ou clé `YOUTUBE_API_KEY`. `contest.enabled` faux = « Prochainement »
pour les clients ; l'administrateur garde tout utilisable pour essayer.
"""

from __future__ import annotations

import os
import re
from datetime import datetime, timedelta, timezone
from typing import Callable
from zoneinfo import ZoneInfo

from . import accounts, quota
from .config import Config, ConfigError
from .db import DB, now
from .log import get_logger

log = get_logger("concours")

PARIS = ZoneInfo("Europe/Paris")
KINDS = {"cadeau": "Carte cadeau", "credit": "Crédit Clipper", "mois": "Mois offert"}
DEFAULT_PRIZES = [
    {"label": "Carte cadeau de 150 €", "value": 150, "kind": "cadeau"},
    {"label": "Carte cadeau de 50 €", "value": 50, "kind": "cadeau"},
    {"label": "1 mois d'abonnement offert", "value": 0, "kind": "mois"},
]
_YT_ID = re.compile(r"(?:youtube\.com/(?:shorts/|watch\?(?:.*&)?v=|live/|embed/)|youtu\.be/)([A-Za-z0-9_-]{11})")


class ContestError(ValueError):
    """Inscription refusée : le message est montré tel quel au client."""


# --- Réglages -----------------------------------------------------------------------------

def enabled(cfg: Config) -> bool:
    return bool(cfg.get("contest.enabled", False))


def prizes(cfg: Config) -> list[dict]:
    raw = cfg.get("contest.prizes") or DEFAULT_PRIZES
    out = []
    for p in list(raw)[:3]:
        kind = p.get("kind") if p.get("kind") in KINDS else "cadeau"
        out.append({"label": str(p.get("label") or "").strip()[:80], "value": float(p.get("value") or 0), "kind": kind})
    return out


def min_views(cfg: Config) -> int:
    return int(cfg.get("contest.min_views", 500))


def save_settings(cfg: Config, body: dict) -> None:
    """Réglages de l'administrateur : marche/arrêt, lots (0 à 150 €), seuil de vues."""
    new = []
    for p in (body.get("prizes") or [])[:3]:
        label = str(p.get("label", "")).strip()[:80]
        try:
            value = float(str(p.get("value", 0)).replace(",", "."))
        except ValueError:
            raise ContestError("Valeur de lot invalide")
        if not 0 <= value <= 150:
            raise ContestError("Chaque lot vaut entre 0 et 150 €")
        kind = p.get("kind") if p.get("kind") in KINDS else "cadeau"
        if not label:
            raise ContestError("Donnez un nom à chaque lot")
        new.append({"label": label, "value": value, "kind": kind})
    if "prizes" in body:
        if len(new) != 3:
            raise ContestError("Il faut 3 lots (1er, 2e, 3e)")
        cfg.save_override("contest.prizes", new)
    if "min_views" in body:
        try:
            mv = int(body["min_views"])
        except (TypeError, ValueError):
            raise ContestError("Seuil de vues invalide")
        if not 0 <= mv <= 1_000_000:
            raise ContestError("Seuil de vues invalide")
        cfg.save_override("contest.min_views", mv)
    if "enabled" in body:
        cfg.save_override("contest.enabled", bool(body["enabled"]))


# --- Semaines -----------------------------------------------------------------------------

def week_of(at: datetime | None = None) -> tuple[str, datetime, datetime]:
    """(clé « AAAA-Wnn », début UTC, fin UTC) de la semaine de concours contenant `at`."""
    local = (at or datetime.now(timezone.utc)).astimezone(PARIS)
    start = (local - timedelta(days=local.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=7)  # 0 h le lundi suivant (heure de Paris, changement d'heure compris)
    y, w, _ = start.isocalendar()
    return f"{y}-W{w:02d}", start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def week_label(key: str) -> str:
    y, w = key.split("-W")
    start = datetime.fromisocalendar(int(y), int(w), 1)
    end = start + timedelta(days=6)
    return f"du {start.day:02d}/{start.month:02d} au {end.day:02d}/{end.month:02d}"


# --- Lecture YouTube ----------------------------------------------------------------------

def _duration_s(iso: str) -> float:
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", iso or "")
    if not m:
        return 0.0
    d, h, mi, s = (int(x or 0) for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + s


class YouTubeReader:
    """Lecture des vidéos publiques : chaîne de l'administrateur connectée, sinon clé d'API."""

    def __init__(self, cfg: Config):
        from googleapiclient.discovery import build

        from .youtube import _credentials, token_path

        if token_path(cfg).exists():
            self.api = build("youtube", "v3", credentials=_credentials(cfg), cache_discovery=False)
        elif os.environ.get("YOUTUBE_API_KEY", "").strip():
            self.api = build("youtube", "v3", developerKey=os.environ["YOUTUBE_API_KEY"].strip(),
                             cache_discovery=False)
        else:
            raise ConfigError("Lecture des vues YouTube impossible : connectez la chaîne dans Réglages "
                              "ou enregistrez une clé d'API YouTube sur la page Concours")

    def details(self, ids: list[str]) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for i in range(0, len(ids), 50):
            res = self.api.videos().list(part="snippet,contentDetails,status,statistics",
                                         id=",".join(ids[i:i + 50])).execute()
            for it in res.get("items", []):
                st, sn = it.get("statistics", {}), it.get("snippet", {})
                out[it["id"]] = {
                    "views": int(st.get("viewCount", 0)), "likes": int(st.get("likeCount", 0)),
                    "duration": _duration_s(it.get("contentDetails", {}).get("duration", "")),
                    "privacy": it.get("status", {}).get("privacyStatus", ""),
                    "published_at": sn.get("publishedAt", ""), "description": sn.get("description", ""),
                    "title": sn.get("title", ""),
                }
        return out


Reader = Callable[[Config], YouTubeReader]


def _read(cfg: Config, db: DB, ids: list[str], reader: Reader | None) -> dict[str, dict]:
    batches = (len(ids) + 49) // 50
    if not quota.can_spend(cfg, db, batches * quota.cost(cfg, "list")):
        raise ContestError("Lecture YouTube indisponible aujourd'hui (quota atteint) : réessayez demain")
    for _ in range(batches):
        quota.spend(cfg, db, "list")
    return (reader or YouTubeReader)(cfg).details(ids)


def video_id(url: str) -> str | None:
    m = _YT_ID.search((url or "").strip())
    return m.group(1) if m else None


def _proof(code: str) -> str:
    return f"/r/{code}".lower()


def _problem(cfg: Config, clip, info: dict | None, code: str) -> str | None:
    """Raison de refus d'une vidéo pour un clip (None = conforme)."""
    if info is None:
        return "Vidéo introuvable sur YouTube (supprimée ou lien erroné)"
    if info["privacy"] != "public":
        return "La vidéo n'est pas publique sur YouTube"
    length = float(clip["end"]) - float(clip["start"])
    if abs(info["duration"] - length) > float(cfg.get("contest.duration_tolerance_s", 3)):
        return "Cette vidéo n'a pas la durée du clip choisi : inscrivez le clip Clipper tel quel"
    try:
        published = datetime.fromisoformat(info["published_at"].replace("Z", "+00:00"))
        if published < datetime.fromisoformat(clip["created_at"]) - timedelta(hours=1):
            return "Cette vidéo a été publiée avant la création du clip"
    except ValueError:
        pass
    if _proof(code) not in (info["description"] or "").lower():
        return "Votre lien de parrainage n'est pas dans la description de la vidéo"
    return None


# --- Inscriptions -------------------------------------------------------------------------

def _active_entries(cfg: Config, db: DB, user_id: int, at: datetime | None = None) -> list:
    since = ((at or datetime.now(timezone.utc)) - timedelta(weeks=int(cfg.get("contest.entry_weeks", 4)))).isoformat(timespec="seconds")
    return db.conn.execute("SELECT * FROM contest_entries WHERE user_id=? AND status='ok' AND created_at >= ?",
                           (user_id, since)).fetchall()


def clean_alias(alias: str) -> str:
    alias = re.sub(r"\s+", " ", (alias or "").strip())
    if not 2 <= len(alias) <= 24 or not re.fullmatch(r"[\w .'@-]+", alias):
        raise ContestError("Pseudo de 2 à 24 caractères (lettres, chiffres, espaces, . ' @ -)")
    if "@" in alias and "." in alias.split("@")[-1]:
        raise ContestError("Pour votre vie privée, choisissez un pseudo plutôt qu'une adresse e-mail")
    return alias


def enter(cfg: Config, db: DB, user, clip, url: str, alias: str, reader: Reader | None = None,
          at: datetime | None = None) -> int:
    """Inscrit un clip publié sur YouTube. Renvoie l'id de l'inscription (ContestError sinon)."""
    from . import growth

    if not enabled(cfg) and not user["is_admin"]:
        raise ContestError("Le concours ouvre bientôt : vous serez prévenu dès son lancement")
    if not user["is_admin"] and not accounts.is_active(user):
        raise ContestError("Le concours est réservé aux abonnés : réactivez votre abonnement pour participer")
    alias = clean_alias(alias)
    if clip["status"] in ("hors_duree", "rejete"):
        raise ContestError("Ce clip ne peut pas concourir")
    vid = video_id(url)
    if not vid:
        raise ContestError("Collez le lien YouTube de votre clip publié (youtube.com/shorts/… ou youtu.be/…)")
    if db.conn.execute("SELECT 1 FROM contest_entries WHERE yt_video=? AND status != 'retire_user'", (vid,)).fetchone():
        raise ContestError("Cette vidéo YouTube est déjà inscrite au concours")
    if db.conn.execute("SELECT 1 FROM contest_entries WHERE clip_id=? AND status='ok'", (clip["id"],)).fetchone():
        raise ContestError("Ce clip est déjà inscrit")
    limit = int(cfg.get("contest.max_entries", 5))
    if len(_active_entries(cfg, db, user["id"], at)) >= limit:
        raise ContestError(f"{limit} clips maximum en même temps : retirez-en un pour en inscrire un autre")
    code = growth.ref_code(db, db.user(user["id"]))
    info = _read(cfg, db, [vid], reader).get(vid)
    problem = _problem(cfg, clip, info, code)
    if problem:
        raise ContestError(problem)
    week, _, _ = week_of(at)
    stamp = (at or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    db.update_user(user["id"], contest_alias=alias)
    with db.tx() as c:
        cur = c.execute(
            "INSERT INTO contest_entries(user_id, clip_id, yt_video, url, created_at, week, week_start_views,"
            " views, likes, checked_at, status) VALUES (?,?,?,?,?,?,?,?,?,?, 'ok')",
            (user["id"], clip["id"], vid, f"https://youtube.com/shorts/{vid}", stamp, week,
             info["views"], info["views"], info["likes"], stamp))
        entry_id = cur.lastrowid
    log.info("Concours : clip %s inscrit par le compte %s (vidéo %s)", clip["id"], user["id"], vid)
    return entry_id


def withdraw(db: DB, user_id: int, entry_id: int) -> None:
    with db.tx() as c:
        cur = c.execute("UPDATE contest_entries SET status='retire_user', reason='Retiré par le participant'"
                        " WHERE id=? AND user_id=? AND status='ok'", (entry_id, user_id))
    if not cur.rowcount:
        raise ContestError("Inscription introuvable")


def refresh(cfg: Config, db: DB, reader: Reader | None = None) -> int:
    """Relève les vues des clips en lice et revérifie les vidéos (retirées si plus conformes)."""
    rows = db.conn.execute(
        "SELECT e.*, c.start, c.end, c.created_at AS clip_created, u.ref_code FROM contest_entries e"
        " JOIN clips c ON c.id = e.clip_id JOIN users u ON u.id = e.user_id WHERE e.status='ok'").fetchall()
    if not rows:
        return 0
    infos = _read(cfg, db, sorted({r["yt_video"] for r in rows}), reader)
    stamp = now()
    for r in rows:
        info = infos.get(r["yt_video"])
        clip = {"start": r["start"], "end": r["end"], "created_at": r["clip_created"]}
        problem = _problem(cfg, clip, info, r["ref_code"] or "")
        with db.tx() as c:
            if problem:
                c.execute("UPDATE contest_entries SET status='retire', reason=?, checked_at=? WHERE id=?",
                          (problem, stamp, r["id"]))
                log.info("Concours : inscription %s retirée (%s)", r["id"], problem)
            else:
                c.execute("UPDATE contest_entries SET views=?, likes=?, checked_at=? WHERE id=?",
                          (max(info["views"], r["views"] or 0), info["likes"], stamp, r["id"]))
    return len(rows)


def stale(db: DB, hours: float = 3) -> bool:
    limit = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(timespec="seconds")
    return bool(db.conn.execute("SELECT 1 FROM contest_entries WHERE status='ok' AND (checked_at IS NULL OR checked_at < ?)"
                                " LIMIT 1", (limit,)).fetchone())


# --- Classement ---------------------------------------------------------------------------

def _flag(score: int, likes_gain: int) -> str | None:
    if score >= 1000 and likes_gain < score * 0.004:
        return "Beaucoup de vues pour très peu de j'aime : vérifiez que les vues ne sont pas achetées"
    return None


def ranking(db: DB, week: str | None = None, limit: int = 10, include_admin: bool = False) -> list[dict]:
    """Classement en direct : meilleur clip de chaque participant (vues gagnées cette semaine)."""
    week = week or week_of()[0]
    rows = db.conn.execute(
        "SELECT e.*, u.contest_alias, u.is_admin, c.title, c.topic FROM contest_entries e"
        " JOIN users u ON u.id = e.user_id JOIN clips c ON c.id = e.clip_id"
        " WHERE e.status='ok' AND e.week=?", (week,)).fetchall()
    best: dict[int, dict] = {}
    for r in rows:
        if r["is_admin"] and not include_admin:
            continue
        score = max(0, (r["views"] or 0) - (r["week_start_views"] or 0))
        if r["user_id"] not in best or score > best[r["user_id"]]["score"]:
            best[r["user_id"]] = {"user_id": r["user_id"], "entry_id": r["id"], "alias": r["contest_alias"] or "Créateur",
                                  "score": score, "title": r["title"] or r["topic"], "url": r["url"],
                                  "likes": r["likes"] or 0}
    out = sorted(best.values(), key=lambda x: (-x["score"], x["entry_id"]))
    for i, x in enumerate(out, 1):
        x["rank"] = i
    return out[:limit]


def close_due(cfg: Config, db: DB, reader: Reader | None = None, at: datetime | None = None) -> list[str]:
    """Clôture les semaines terminées : relevé final, classement figé, inscriptions passées à la semaine suivante."""
    if not enabled(cfg):
        return []
    current, _, _ = week_of(at)
    old = [r[0] for r in db.conn.execute(
        "SELECT DISTINCT week FROM contest_entries WHERE status='ok' AND week < ? ORDER BY week", (current,))]
    if not old:
        return []
    try:
        refresh(cfg, db, reader)
    except Exception as exc:  # noqa: BLE001
        log.error("Concours : relevé final impossible (%s), clôture remise au prochain passage", exc)
        return []
    closed = []
    for week in old:
        if db.conn.execute("SELECT 1 FROM contest_weeks WHERE week=?", (week,)).fetchone():
            continue
        board = [x for x in ranking(db, week, limit=50) if x["score"] >= min_views(cfg)]
        board = [x for x in board if accounts.is_active(db.user(x["user_id"]))][:6]
        stamp = now()
        with db.tx() as c:
            c.execute("INSERT INTO contest_weeks(week, closed_at) VALUES (?,?)", (week, stamp))
            for pos, x in enumerate(board, 1):
                entry = db.conn.execute("SELECT likes, week_start_views FROM contest_entries WHERE id=?",
                                        (x["entry_id"],)).fetchone()
                c.execute("INSERT INTO contest_results(week, pos, user_id, entry_id, alias, title, url, score, flag,"
                          " status, created_at) VALUES (?,?,?,?,?,?,?,?,?, 'a_verifier', ?)",
                          (week, pos, x["user_id"], x["entry_id"], x["alias"], x["title"], x["url"], x["score"],
                           _flag(x["score"], entry["likes"] or 0), stamp))
        closed.append(week)
        log.info("Concours : semaine %s clôturée (%d classé(s))", week, len(board))
        try:
            from . import automation

            if board:
                automation.admin_alert(cfg, db, f"concours-{week}", "🏆 Concours : podium à vérifier",
                                       f"Semaine {week_label(week)} : validez les gagnants.", "/concours#podium",
                                       every_hours=0)
        except Exception as exc:  # noqa: BLE001
            log.error("Alerte concours : %s", exc)
    # Les clips encore en lice passent à la semaine en cours (le compteur repart de leurs vues actuelles).
    window = (at or datetime.now(timezone.utc)) - timedelta(weeks=int(cfg.get("contest.entry_weeks", 4)))
    with db.tx() as c:
        c.execute("UPDATE contest_entries SET status='termine', reason='Fin de sa période de concours'"
                  " WHERE status='ok' AND week < ? AND created_at < ?", (current, window.isoformat(timespec="seconds")))
        c.execute("UPDATE contest_entries SET week=?, week_start_views=views WHERE status='ok' AND week < ?",
                  (current, current))
    return closed


# --- Podium et lots -----------------------------------------------------------------------

def podium(cfg: Config, db: DB, week: str) -> list[dict]:
    """Classement figé d'une semaine : les 3 premiers non disqualifiés reçoivent un lot."""
    rows = [dict(r) for r in db.conn.execute("SELECT * FROM contest_results WHERE week=? ORDER BY pos", (week,))]
    lots = prizes(cfg)
    place = 0
    for r in rows:
        if r["status"] == "disqualifie" or place >= 3:
            r["place"], r["prize"] = None, None
            continue
        r["place"] = place + 1
        r["prize"] = ({"label": r["prize_label"], "value": r["prize_value"], "kind": r["prize_kind"]}
                      if r["prize_label"] else lots[place] if place < len(lots) else None)
        place += 1
    return rows


def weeks_closed(db: DB, limit: int = 6) -> list[str]:
    return [r[0] for r in db.conn.execute("SELECT week FROM contest_weeks ORDER BY week DESC LIMIT ?", (limit,))]


def _row(cfg: Config, db: DB, week: str, pos: int) -> dict:
    for r in podium(cfg, db, week):
        if r["pos"] == pos:
            return r
    raise ContestError("Ligne du classement introuvable")


def validate(cfg: Config, db: DB, week: str, pos: int) -> dict:
    """L'administrateur valide un gagnant : lot figé, versé tout seul si c'est un crédit Clipper."""
    from . import billing, notify
    from .business import monthly_price

    r = _row(cfg, db, week, pos)
    if r["status"] != "a_verifier" or not r["place"] or not r["prize"]:
        raise ContestError("Seul un gagnant du podium encore à vérifier peut être validé")
    prize = r["prize"]
    user = db.user(r["user_id"])
    status = "valide"
    amount = prize["value"]
    if prize["kind"] in ("credit", "mois"):
        if prize["kind"] == "mois":
            amount = round(monthly_price(cfg, user), 2) if user else 0
        if amount > 0 and user and user["stripe_customer"]:
            billing.stripe_request("POST", f"/customers/{user['stripe_customer']}/balance_transactions", {
                "amount": -int(round(amount * 100)), "currency": "eur",
                "description": f"Concours Clipper {week} : {prize['label']}"})
            status = "envoye"
    with db.tx() as c:
        c.execute("UPDATE contest_results SET status=?, prize_label=?, prize_value=?, prize_kind=?, decided_at=?"
                  " WHERE week=? AND pos=?", (status, prize["label"], amount, prize["kind"], now(), week, pos))
    if user:
        text = (f"🏆 Bravo ! Votre clip finit {r['place']}{'er' if r['place'] == 1 else 'e'} du concours Clipper "
                f"de la semaine {week_label(week)} avec {r['score']} vues. Votre lot : {prize['label']}.")
        if status == "envoye":
            text += " Il est déjà déduit de votre prochaine facture."
        else:
            text += " Nous vous l'envoyons ici même sous 7 jours."
        db.add_support_message(user["id"], None, "admin", text)
        notify.notify(cfg, db, user["id"], "🏆 Vous avez gagné le concours Clipper !", text[:140], "/assistant")
    return {"status": status}


def disqualify(cfg: Config, db: DB, week: str, pos: int, reason: str) -> None:
    r = _row(cfg, db, week, pos)
    if r["status"] in ("valide", "envoye"):
        raise ContestError("Ce lot est déjà attribué")
    with db.tx() as c:
        c.execute("UPDATE contest_results SET status='disqualifie', reason=?, decided_at=? WHERE week=? AND pos=?",
                  ((reason or "Règlement non respecté")[:200], now(), week, pos))
        c.execute("UPDATE contest_entries SET status='retire', reason=? WHERE id=?",
                  ((reason or "Disqualifié")[:200], r["entry_id"]))


def mark_sent(cfg: Config, db: DB, week: str, pos: int) -> None:
    r = _row(cfg, db, week, pos)
    if r["status"] != "valide":
        raise ContestError("Validez d'abord ce gagnant")
    with db.tx() as c:
        c.execute("UPDATE contest_results SET status='envoye' WHERE week=? AND pos=?", (week, pos))


def winners(cfg: Config, db: DB, limit_weeks: int = 4) -> list[dict]:
    """Palmarès public : gagnants validés des dernières semaines (pseudo seulement)."""
    out = []
    for week in weeks_closed(db, limit_weeks):
        rows = [r for r in podium(cfg, db, week) if r["status"] in ("valide", "envoye")]
        if rows:
            out.append({"week": week, "label": week_label(week),
                        "rows": [{"place": r["place"], "alias": r["alias"], "score": r["score"],
                                  "prize": r["prize_label"]} for r in rows]})
    return out


def my_entries(db: DB, user_id: int, limit: int = 20) -> list[dict]:
    rows = db.conn.execute(
        "SELECT e.*, c.title, c.topic FROM contest_entries e JOIN clips c ON c.id = e.clip_id"
        " WHERE e.user_id=? AND e.status != 'retire_user' ORDER BY e.id DESC LIMIT ?", (user_id, limit)).fetchall()
    return [{"id": r["id"], "title": r["title"] or r["topic"], "url": r["url"], "status": r["status"],
             "reason": r["reason"], "score": max(0, (r["views"] or 0) - (r["week_start_views"] or 0)),
             "views": r["views"] or 0} for r in rows]


def reader_ready(cfg: Config) -> bool:
    from .youtube import token_path

    return token_path(cfg).exists() or bool(os.environ.get("YOUTUBE_API_KEY", "").strip())
