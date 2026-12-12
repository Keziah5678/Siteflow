"""Automatisations du business : ce qui se passe tout seul, sans que personne n'ait à y penser.

- Vidéo prête : publication automatique des meilleurs clips (offre Pro, si activée), notification
  au client, alerte « crédits bientôt épuisés » (une fois par mois, à 80 %).
- Administrateur : notification à chaque nouvel abonné, alerte si le traitement est en pause
  (clé manquante ou épuisée), résumé de la journée chaque soir.
Les alertes de l'administrateur sont limitées dans le temps (data/alerts.json) pour ne pas harceler.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import accounts, mailer, notify
from .config import Config
from .db import DB
from .log import get_logger

log = get_logger("automatisation")


# --- Vidéo prête -----------------------------------------------------------------------

def on_video_ready(cfg: Config, db: DB, video_id: str) -> None:
    from . import publish

    v = db.video(video_id)
    if not v:
        return
    auto = 0
    try:
        auto = publish.auto_queue(cfg, db, video_id)
        if auto:
            publish.publish(cfg, db, user_id=v["user_id"])
    except Exception as exc:  # noqa: BLE001
        log.warning("[%s] Publication automatique : %s", video_id, exc)
    n = len([c for c in db.clips(video_id) if c["status"] not in ("hors_duree", "rejete")])
    if n:
        title = (v["title"] or "votre vidéo")[:60]
        body = f"« {title} » : touchez pour voir et publier vos clips."
        if auto:
            body = (f"« {title} » : {auto} meilleurs clips partent sur votre chaîne, espacés dans la journée." if auto > 1
                    else f"« {title} » : le meilleur clip part sur votre chaîne.")
        s = "s" if n > 1 else ""
        notify.notify(cfg, db, v["user_id"], f"✅ {n} clip{s} prêt{s} !", body, f"/video/{video_id}")
        owner = db.user(v["user_id"]) if v["user_id"] else None
        if owner is not None and not owner["is_admin"]:
            mailer.clips_ready(cfg, owner, v["title"] or "", n, video_id)
            from . import analytics
            analytics.track(cfg, "clips_prets", analytics.user_id(owner["id"]), {
                "nb_clips": n, "publication_auto": auto, "duree_video_min": round((v["duration"] or 0) / 60)})
    if v["user_id"]:
        credits_check(cfg, db, db.user(v["user_id"]))


def credits_check(cfg: Config, db: DB, user) -> bool:
    """Prévient le client (une fois par mois) quand 80 % de ses crédits sont utilisés."""
    if not user or user["is_admin"] or not accounts.is_active(user):
        return False
    limit = accounts.limit_credits(cfg, user)
    used = accounts.used_credits(cfg, db, user["id"])
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    if not limit or used < 0.8 * limit or user["credit_alert"] == month:
        return False
    db.update_user(user["id"], credit_alert=month)
    left = max(0, int(limit - used))
    notify.notify(cfg, db, user["id"], "⚡ Crédits bientôt épuisés",
                  f"Il vous reste {left:,} crédits ce mois-ci. Passez à la formule supérieure pour continuer sans attendre."
                  .replace(",", " "), "/compte#offres")
    return True


# --- Administrateur -------------------------------------------------------------------

def _alerts_path(cfg: Config):
    return cfg.data_dir / "alerts.json"


def admin_alert(cfg: Config, db: DB, key: str, title: str, body: str, url: str = "/",
                every_hours: float = 12) -> bool:
    """Notification à l'administrateur, au plus une fois toutes les `every_hours` heures pour la même clé."""
    path = _alerts_path(cfg)
    try:
        seen = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except ValueError:
        seen = {}
    now = datetime.now(timezone.utc)
    last = seen.get(key)
    if last and datetime.fromisoformat(last) > now - timedelta(hours=every_hours):
        return False
    seen[key] = now.isoformat(timespec="seconds")
    path.write_text(json.dumps(seen), encoding="utf-8")
    notify.notify(cfg, db, None, title, body, url)
    return True


def new_subscriber(cfg: Config, db: DB, user) -> None:
    from .business import monthly_price

    plan = accounts.plans(cfg).get(user["plan"] or "", {}).get("name", "")
    period = "annuel" if user["billing"] == "year" else "mensuel"
    notify.notify(cfg, db, None, "💶 Nouveau client !",
                  f"{user['email']} · {plan} {period} (+{monthly_price(cfg, user):.0f} €/mois)".replace(".", ","),
                  "/resultats")
    mailer.welcome(cfg, user, plan)


def daily_summary(cfg: Config, db: DB, at: datetime | None = None) -> bool:
    """Chaque soir (21 h, heure de Paris), le résumé de la journée à l'administrateur."""
    from .business import summary

    at = at or datetime.now(timezone.utc)
    local = at.astimezone(ZoneInfo(cfg.get("publish.timezone", "Europe/Paris")))
    if local.hour < int(cfg.get("business.summary_hour", 21)):
        return False
    day_start = local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    since = day_start.isoformat(timespec="seconds")
    videos = db.conn.execute("SELECT COUNT(*) FROM videos WHERE created_at >= ?", (since,)).fetchone()[0]
    clips = db.conn.execute("SELECT COUNT(*) FROM clips WHERE created_at >= ? AND status != 'hors_duree'",
                            (since,)).fetchone()[0]
    signups = db.conn.execute("SELECT COUNT(*) FROM users WHERE created_at >= ? AND is_admin = 0",
                              (since,)).fetchone()[0]
    b = summary(cfg, db, at)
    body = (f"{videos} vidéo(s), {clips} clip(s), {signups} inscription(s) · "
            f"{b['active']} abonné(s), {b['mrr_ttc']:.0f} €/mois, marge {b['margin']:.0f} €").replace(".", ",")
    sent = admin_alert(cfg, db, "resume:" + local.date().isoformat(), "📊 Votre journée Clipper", body,
                       "/resultats", every_hours=24 * 365)
    if sent:
        try:
            recap_email(cfg, db, local, since, videos, clips, signups, b)
        except Exception as exc:  # noqa: BLE001 — le récap par e-mail ne bloque jamais le reste
            log.warning("Récap du soir par e-mail : %s", exc)
    return sent


def admin_email(cfg: Config) -> str | None:
    """Adresse où l'administrateur reçoit ses récaps : `email.admin_to`, sinon sa boîte Gmail reliée."""
    from . import composio

    to = str(cfg.get("email.admin_to", "") or "").strip()
    if to:
        return to
    return composio.gmail_address(cfg) if mailer.via(cfg) == "gmail" else None


def recap_email(cfg: Config, db: DB, local: datetime, since: str, videos: int, clips: int, signups: int,
                b: dict) -> bool:
    """Le récap du soir par e-mail : la journée, l'argent, et ce qui attend une action de l'administrateur."""
    if not cfg.get("email.daily_recap", True) or not mailer.enabled(cfg):
        return False
    to = admin_email(cfg)
    if not to:
        return False
    q = lambda sql, *a: db.conn.execute(sql, a).fetchone()[0]  # noqa: E731
    new_subs = q("SELECT COUNT(*) FROM users WHERE is_admin=0 AND activated_at >= ?", since)
    commissions = q("SELECT COALESCE(SUM(amount_eur),0) FROM commission_lines WHERE status='ok' AND created_at >= ?", since)
    todo = {
        "Candidatures d'ambassadeur à vérifier": q("SELECT COUNT(*) FROM ambassador_apps WHERE status='verif'"),
        "Retraits à virer": q("SELECT COUNT(*) FROM withdrawals WHERE status='demande'"),
        "Coordonnées bancaires à valider": q("SELECT COUNT(*) FROM users WHERE payout_iban IS NOT NULL "
                                             "AND payout_iban != '' AND payout_ok=0"),
        "Questions de clients sans réponse": q("SELECT COUNT(*) FROM (SELECT 1 FROM support GROUP BY user_id, guest "
                                               "HAVING SUM(escalated) > 0)"),
    }
    day = {
        "Inscriptions": signups, "Nouveaux abonnés": new_subs, "Vidéos importées": videos, "Clips créés": clips,
        "Commissions d'ambassadeurs": f"{commissions:.2f} €",
    }
    money = {
        "Abonnés actifs": b["active"], "Revenu mensuel (TTC)": f"{b['mrr_ttc']:.0f} €",
        "Marge du mois estimée": f"{b['margin']:.0f} €", "Résiliations prévues": b["cancelling"],
    }
    return mailer.admin_recap(cfg, to, local.strftime("%d/%m/%Y"), day, money, todo)
