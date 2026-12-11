"""Robot des ambassadeurs : candidature, preuve du compte, décision, coordonnées bancaires, retraits.

Parcours (page `/ambassadeurs/espace`) :
1. Le candidat donne son compte TikTok ou YouTube. Clipper lui remet un code (`CLIPPER-XXXXXX`).
2. Il colle ce code dans sa bio TikTok ou dans la description de sa chaîne YouTube : c'est la preuve
   que le compte est bien à lui (personne d'autre ne peut modifier sa bio).
3. « Vérifier » : le robot lit le profil public (TikTok : page du profil ; YouTube : API, 1 unité),
   cherche le code, compte les abonnés et les vidéos, puis décide tout seul :
   - code absent → rien n'est refusé, il peut réessayer (10 vérifications par jour au plus) ;
   - compte déjà utilisé par un autre ambassadeur, ou moins de `growth.ambassador_min_followers`
     abonnés / `growth.ambassador_min_videos` vidéos → refus motivé, l'administrateur est prévenu ;
   - sinon → accepté : commission `growth.ambassador_pct` %, lien personnel, notification.
   Si le profil ne peut pas être lu (TikTok bloque, quota YouTube…) ou si `growth.ambassador_auto`
   est faux, la candidature passe en « à vérifier » et l'administrateur décide dans Résultats.
4. Coordonnées de paiement (titulaire + IBAN, mot de passe exigé) : IBAN vérifié (clé de contrôle),
   chiffré dans la base (clé tirée de `secret.key`), e-mail d'avertissement à chaque changement,
   retraits bloqués `payout_change_hold_hours` heures après un changement.
5. Les commissions s'ajoutent toutes seules chaque mois (`growth.accrue_commissions`). Elles deviennent
   retirables après `payout_hold_days` jours (délai de remboursement). « Retirer » (dès `payout_min_eur` €)
   crée une demande ; l'administrateur fait le virement depuis sa banque puis touche « Virement fait »
   (ou refuse avec un motif). L'ambassadeur est prévenu dans les deux cas.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Callable

from . import accounts, growth
from .config import Config
from .db import DB, now
from .log import get_logger

log = get_logger("ambassadeurs")

PLATFORMS = {"tiktok": "TikTok", "youtube": "YouTube"}
CHECKS_PER_DAY = 10
RETRY_DAYS = 30  # après un refus, nouvelle candidature possible au bout de 30 jours
_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


class AmbassadorError(ValueError):
    """Message lisible par le candidat."""


class ProfileUnavailable(Exception):
    """Le profil n'a pas pu être lu (blocage, réseau, quota) : examen par l'administrateur."""


# --- Réglages ----------------------------------------------------------------------------

def rules(cfg: Config) -> dict:
    g = lambda k, d: cfg.get(f"growth.{k}", d)  # noqa: E731
    return {
        "auto": bool(g("ambassador_auto", True)),
        "pct": float(g("ambassador_pct", 25) or 0),
        "months": int(g("ambassador_months", 12) or 12),
        "min_followers": int(g("ambassador_min_followers", 1000) or 0),
        "min_videos": int(g("ambassador_min_videos", 5) or 0),
        "payout_min": float(g("payout_min_eur", 20) or 0),
        "hold_days": int(g("payout_hold_days", 30) or 0),
        "change_hold_hours": int(g("payout_change_hold_hours", 72) or 0),
    }


# --- Profil TikTok / YouTube --------------------------------------------------------------

_TT = re.compile(r"tiktok\.com/@([A-Za-z0-9._]{2,24})", re.I)
_YT_HANDLE = re.compile(r"youtube\.com/@([A-Za-z0-9._\-]{3,30})", re.I)
_YT_CHANNEL = re.compile(r"youtube\.com/channel/(UC[A-Za-z0-9_\-]{22})", re.I)


def parse_profile(platform: str, text: str) -> str:
    """Nom du compte à partir d'un lien ou d'un « @pseudo ». Lève AmbassadorError si illisible."""
    text = (text or "").strip()
    if platform == "tiktok":
        m = _TT.search(text)
        handle = m.group(1) if m else text.lstrip("@")
        if re.fullmatch(r"[A-Za-z0-9._]{2,24}", handle):
            return handle.lower()
        raise AmbassadorError("Lien TikTok illisible : collez l'adresse de votre profil (tiktok.com/@votrenom)")
    if platform == "youtube":
        m = _YT_CHANNEL.search(text)
        if m:
            return m.group(1)
        m = _YT_HANDLE.search(text)
        handle = m.group(1) if m else text.lstrip("@")
        if re.fullmatch(r"UC[A-Za-z0-9_\-]{22}", handle):
            return handle
        if re.fullmatch(r"[A-Za-z0-9._\-]{3,30}", handle):
            return "@" + handle.lower()
        raise AmbassadorError("Lien YouTube illisible : collez l'adresse de votre chaîne (youtube.com/@votrechaine)")
    raise AmbassadorError("Choisissez TikTok ou YouTube")


def profile_url(platform: str, handle: str) -> str:
    if platform == "tiktok":
        return f"https://www.tiktok.com/@{handle}"
    return f"https://www.youtube.com/{'channel/' + handle if handle.startswith('UC') else handle}"


def fetch_tiktok(cfg: Config, db: DB, handle: str) -> dict:
    """Profil public TikTok : bio, abonnés, vidéos (page du profil, par le proxy s'il est réglé)."""
    import httpx

    from .ingest import proxy_url

    headers = {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 "
                             "(KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1",
               "Accept-Language": "fr-FR,fr;q=0.9"}
    try:
        r = httpx.get(f"https://www.tiktok.com/@{handle}", headers=headers, timeout=25, follow_redirects=True,
                      proxy=proxy_url(cfg) or None)
    except httpx.HTTPError as exc:
        raise ProfileUnavailable(f"TikTok injoignable : {exc}") from exc
    if r.status_code == 404:
        return {"exists": False}
    if r.status_code >= 400:
        raise ProfileUnavailable(f"TikTok a répondu {r.status_code}")
    return parse_tiktok_page(r.text)


def parse_tiktok_page(page: str) -> dict:
    m = re.search(r'<script[^>]+id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>', page, re.S)
    if m:
        try:
            scope = json.loads(m.group(1)).get("__DEFAULT_SCOPE__", {})
            detail = scope.get("webapp.user-detail", {})
            info = detail.get("userInfo") or {}
            user, stats = info.get("user") or {}, info.get("stats") or info.get("statsV2") or {}
            if user:
                return {"exists": True, "name": user.get("nickname", ""), "bio": user.get("signature", ""),
                        "followers": int(stats.get("followerCount", 0) or 0),
                        "videos": int(stats.get("videoCount", 0) or 0)}
            if detail.get("statusCode") in (10202, 10221, 10222):  # compte introuvable ou banni
                return {"exists": False}
        except (ValueError, TypeError, AttributeError):
            pass
    raise ProfileUnavailable("Profil TikTok illisible (page bloquée ou modifiée)")


def fetch_youtube(cfg: Config, db: DB, handle: str) -> dict:
    """Chaîne YouTube : description, abonnés, vidéos (API YouTube, 1 unité de quota)."""
    from . import quota
    from .contest import YouTubeReader
    from .config import ConfigError

    if not quota.can_spend(cfg, db, quota.cost(cfg, "list")):
        raise ProfileUnavailable("Quota YouTube du jour atteint")
    try:
        api = YouTubeReader(cfg).api
        quota.spend(cfg, db, "list")
        kw = {"id": handle} if handle.startswith("UC") else {"forHandle": handle}
        res = api.channels().list(part="snippet,statistics", **kw).execute()
    except ConfigError as exc:
        raise ProfileUnavailable(str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 — réseau ou API : examen manuel
        raise ProfileUnavailable(f"API YouTube : {exc}") from exc
    items = res.get("items") or []
    if not items:
        return {"exists": False}
    it = items[0]
    st, sn = it.get("statistics", {}), it.get("snippet", {})
    return {"exists": True, "id": it.get("id", ""), "name": sn.get("title", ""), "bio": sn.get("description", ""),
            "followers": 0 if st.get("hiddenSubscriberCount") else int(st.get("subscriberCount", 0) or 0),
            "videos": int(st.get("videoCount", 0) or 0)}


Fetcher = Callable[[Config, DB, str], dict]
FETCHERS: dict[str, Fetcher] = {"tiktok": fetch_tiktok, "youtube": fetch_youtube}


# --- Candidature ---------------------------------------------------------------------------

def application(db: DB, user_id: int):
    return db.conn.execute("SELECT * FROM ambassador_apps WHERE user_id=? ORDER BY id DESC LIMIT 1",
                           (user_id,)).fetchone()


def _new_code() -> str:
    return "CLIPPER-" + "".join(secrets.choice(_CODE_ALPHABET) for _ in range(6))


def apply(cfg: Config, db: DB, user, platform: str, profile: str):
    """Ouvre (ou met à jour) une candidature et renvoie la ligne, avec le code à mettre en bio."""
    if user["is_admin"]:
        raise AmbassadorError("L'administrateur ne peut pas être ambassadeur")
    if user["affiliate_pct"]:
        raise AmbassadorError("Vous êtes déjà ambassadeur")
    handle = parse_profile(platform, profile)
    app = application(db, user["id"])
    if app and app["status"] == "verif":
        raise AmbassadorError("Votre candidature est déjà en cours d'examen par l'équipe")
    if app and app["status"] == "refusee" and not can_retry(app):
        retry = datetime.fromisoformat(app["updated_at"]) + timedelta(days=RETRY_DAYS)
        raise AmbassadorError(f"Nouvelle candidature possible à partir du {retry.strftime('%d/%m/%Y')}")
    if _taken(db, platform, handle, user["id"]):
        raise AmbassadorError("Ce compte est déjà celui d'un ambassadeur Clipper")
    with db.tx() as c:
        if app and app["status"] == "code":
            c.execute("UPDATE ambassador_apps SET platform=?, handle=?, updated_at=? WHERE id=?",
                      (platform, handle, now(), app["id"]))
        else:
            c.execute("INSERT INTO ambassador_apps(user_id, platform, handle, code, status, created_at, updated_at)"
                      " VALUES (?,?,?,?, 'code', ?, ?)", (user["id"], platform, handle, _new_code(), now(), now()))
    return application(db, user["id"])


def can_retry(app) -> bool:
    return datetime.fromisoformat(app["updated_at"]) + timedelta(days=RETRY_DAYS) <= datetime.now(timezone.utc)


def _taken(db: DB, platform: str, handle: str, user_id: int) -> bool:
    return db.conn.execute("SELECT 1 FROM ambassador_apps WHERE platform=? AND lower(handle)=lower(?) AND user_id<>?"
                           " AND status IN ('acceptee', 'verif')", (platform, handle, user_id)).fetchone() is not None


def _set(db: DB, app_id: int, **fields) -> None:
    fields["updated_at"] = now()
    cols = ", ".join(f"{k}=?" for k in fields)
    with db.tx() as c:
        c.execute(f"UPDATE ambassador_apps SET {cols} WHERE id=?", (*fields.values(), app_id))


def check(cfg: Config, db: DB, user) -> dict:
    """Le robot vérifie le compte et décide. Renvoie {status, message}."""
    app = application(db, user["id"])
    if app is None or app["status"] != "code":
        raise AmbassadorError("Aucune candidature à vérifier")
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    checks = app["checks"] if (app["checks_day"] or "") == today else 0
    if checks >= CHECKS_PER_DAY:
        raise AmbassadorError("Trop de vérifications aujourd'hui : réessayez demain")
    _set(db, app["id"], checks=checks + 1, checks_day=today)
    r = rules(cfg)
    label = PLATFORMS[app["platform"]]
    try:
        prof = FETCHERS[app["platform"]](cfg, db, app["handle"])
    except ProfileUnavailable as exc:
        log.warning("Candidature %s : profil illisible (%s)", app["id"], exc)
        return _to_review(cfg, db, app, user, f"Profil {label} illisible automatiquement ({exc})")
    if not prof.get("exists"):
        return {"status": "code", "message": f"Compte {label} introuvable : vérifiez le lien de votre profil."}
    if app["code"].lower() not in (prof.get("bio") or "").lower():
        where = "votre bio TikTok" if app["platform"] == "tiktok" else "la description de votre chaîne YouTube"
        return {"status": "code", "message": f"Code {app['code']} introuvable dans {where}. Ajoutez-le, enregistrez, "
                                             "puis réessayez dans une minute."}
    _set(db, app["id"], followers=prof.get("followers", 0), videos=prof.get("videos", 0),
         name=(prof.get("name") or "")[:120])
    if _taken(db, app["platform"], app["handle"], user["id"]):
        return refuse(cfg, db, app["id"], "Ce compte est déjà celui d'un autre ambassadeur", by_robot=True)
    if prof.get("followers", 0) < r["min_followers"]:
        return refuse(cfg, db, app["id"], f"Moins de {r['min_followers']:,} abonnés".replace(",", " ")
                      + f" ({prof.get('followers', 0)} aujourd'hui)", by_robot=True)
    if prof.get("videos", 0) < r["min_videos"]:
        return refuse(cfg, db, app["id"], f"Moins de {r['min_videos']} vidéos publiées "
                      f"({prof.get('videos', 0)} aujourd'hui)", by_robot=True)
    if not r["auto"]:
        return _to_review(cfg, db, app, user, "Validation manuelle activée")
    return accept(cfg, db, app["id"])


def _to_review(cfg: Config, db: DB, app, user, why: str) -> dict:
    from . import notify

    _set(db, app["id"], status="verif", reason=why)
    notify.notify(cfg, db, None, "👀 Candidature ambassadeur à vérifier",
                  f"{user['email']} ({PLATFORMS[app['platform']]} {app['handle']}) : {why}", "/resultats#ambassadeurs")
    return {"status": "verif", "message": "Votre candidature est transmise à l'équipe : réponse sous 48 h."}


def accept(cfg: Config, db: DB, app_id: int) -> dict:
    from . import mailer, notify

    app = db.conn.execute("SELECT * FROM ambassador_apps WHERE id=?", (app_id,)).fetchone()
    user = db.user(app["user_id"])
    r = rules(cfg)
    db.update_user(user["id"], affiliate_pct=r["pct"])
    growth.ref_code(db, db.user(user["id"]))
    _set(db, app_id, status="acceptee", reason="")
    notify.notify(cfg, db, user["id"], "🤝 Bienvenue chez les ambassadeurs !",
                  "Votre lien personnel est prêt dans votre espace ambassadeur.", "/ambassadeurs/espace")
    notify.notify(cfg, db, None, "🤝 Nouvel ambassadeur",
                  f"{user['email']} ({PLATFORMS[app['platform']]} {app['handle']}, {app['followers']} abonnés)",
                  "/resultats#ambassadeurs")
    mailer.send(cfg, user["email"], "Vous êtes ambassadeur Clipper", mailer.layout("Bienvenue chez les ambassadeurs !", [
        f"Votre compte {PLATFORMS[app['platform']]} est vérifié : vous touchez désormais {r['pct']:g} % de ce que paie "
        f"chaque créateur abonné grâce à votre lien, pendant {r['months']} mois.",
        "Votre lien personnel et vos gains sont dans votre espace ambassadeur. Pensez à renseigner vos coordonnées "
        "bancaires pour pouvoir retirer vos gains.",
        "Vous pouvez maintenant retirer le code de vérification de votre bio."],
        ("Mon espace ambassadeur", f"{mailer.site_url()}/ambassadeurs/espace")),
        "Bienvenue chez les ambassadeurs Clipper : votre lien est dans votre espace ambassadeur.")
    return {"status": "acceptee", "message": "Compte vérifié : vous êtes ambassadeur Clipper !"}


def refuse(cfg: Config, db: DB, app_id: int, reason: str, by_robot: bool = False) -> dict:
    from . import notify

    app = db.conn.execute("SELECT * FROM ambassador_apps WHERE id=?", (app_id,)).fetchone()
    user = db.user(app["user_id"])
    _set(db, app_id, status="refusee", reason=reason)
    if user["affiliate_pct"] and not by_robot:
        db.update_user(user["id"], affiliate_pct=0)
    if by_robot:  # l'administrateur est prévenu de chaque refus du robot (il peut accepter quand même)
        notify.notify(cfg, db, None, "🚫 Candidature ambassadeur refusée",
                      f"{user['email']} ({PLATFORMS[app['platform']]} {app['handle']}) : {reason}",
                      "/resultats#ambassadeurs")
    notify.notify(cfg, db, user["id"], "Candidature ambassadeur", "Votre candidature n'a pas été retenue : "
                  "le motif est dans votre espace ambassadeur.", "/ambassadeurs/espace")
    return {"status": "refusee", "message": f"Candidature non retenue : {reason}."}


def pending_reviews(db: DB) -> list:
    """Candidatures à examiner + refus des 30 derniers jours (l'administrateur peut accepter quand même)."""
    since = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    return db.conn.execute(
        "SELECT a.*, u.email FROM ambassador_apps a JOIN users u ON u.id = a.user_id"
        " WHERE a.status='verif' OR (a.status='refusee' AND a.updated_at >= ?) ORDER BY a.status DESC, a.updated_at DESC",
        (since,)).fetchall()


# --- Coordonnées bancaires (chiffrées) ----------------------------------------------------

_IBAN_LEN = {"FR": 27, "BE": 16, "CH": 21, "LU": 20, "MC": 27, "DE": 22, "ES": 24, "IT": 27, "PT": 25, "NL": 18,
             "AT": 20, "IE": 22, "GB": 22}


def clean_iban(iban: str) -> str:
    """IBAN normalisé, vérifié par sa clé de contrôle (mod 97). Lève AmbassadorError sinon."""
    iban = re.sub(r"[\s\-]", "", iban or "").upper()
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{10,30}", iban):
        raise AmbassadorError("IBAN invalide : il commence par 2 lettres (FR76…)")
    if iban[:2] in _IBAN_LEN and len(iban) != _IBAN_LEN[iban[:2]]:
        raise AmbassadorError(f"IBAN invalide : un IBAN {iban[:2]} compte {_IBAN_LEN[iban[:2]]} caractères")
    digits = "".join(str(int(ch, 36)) for ch in iban[4:] + iban[:4])
    if int(digits) % 97 != 1:
        raise AmbassadorError("IBAN invalide : vérifiez les chiffres (la clé de contrôle ne correspond pas)")
    return iban


def mask_iban(iban: str) -> str:
    return f"{iban[:4]} •••• •••• {iban[-4:]}" if iban else ""


def _fernet(cfg: Config):
    from cryptography.fernet import Fernet

    from .web.auth import secret_key

    raw = hashlib.sha256(b"clipper-iban:" + secret_key(cfg.data_dir)).digest()
    return Fernet(base64.urlsafe_b64encode(raw))


def encrypt(cfg: Config, text: str) -> str:
    return _fernet(cfg).encrypt(text.encode()).decode()


def decrypt(cfg: Config, token: str | None) -> str:
    if not token:
        return ""
    try:
        return _fernet(cfg).decrypt(token.encode()).decode()
    except Exception:  # noqa: BLE001 — clé changée : coordonnées à ressaisir
        return ""


def set_payout(cfg: Config, db: DB, user, name: str, iban: str, password: str) -> str:
    """Enregistre titulaire + IBAN (mot de passe exigé). Renvoie l'IBAN masqué."""
    from . import mailer

    if not user["affiliate_pct"]:
        raise AmbassadorError("Réservé aux ambassadeurs")
    if not accounts.check_password(password or "", user["pw_hash"]):
        raise AmbassadorError("Mot de passe incorrect")
    name = re.sub(r"\s+", " ", (name or "").strip())
    if not 3 <= len(name) <= 80:
        raise AmbassadorError("Indiquez le nom du titulaire du compte, comme sur votre RIB")
    iban = clean_iban(iban)
    first = not user["payout_iban"]
    db.update_user(user["id"], payout_name=name, payout_iban=encrypt(cfg, iban),
                   payout_set_at=None if first else now())  # date d'un CHANGEMENT (pas la première saisie)
    if not first:
        mailer.send(cfg, user["email"], "Vos coordonnées bancaires Clipper ont changé", mailer.layout(
            "Coordonnées bancaires modifiées", [
                f"Le compte qui reçoit vos commissions d'ambassadeur est maintenant {mask_iban(iban)}.",
                "Par sécurité, les retraits sont suspendus quelques jours après un changement.",
                "Ce n'est pas vous ? Changez votre mot de passe et écrivez tout de suite à l'assistant Clipper."]),
            f"Vos coordonnées bancaires Clipper ont changé ({mask_iban(iban)}).")
    return mask_iban(iban)


# --- Solde et retraits ---------------------------------------------------------------------

def balance(cfg: Config, db: DB, user_id: int, at: datetime | None = None) -> dict:
    at = at or datetime.now(timezone.utc)
    r = rules(cfg)
    one = lambda q, *a: float(db.conn.execute(q, a).fetchone()[0] or 0)  # noqa: E731
    matured_before = (at - timedelta(days=r["hold_days"])).isoformat()
    earned = one("SELECT SUM(amount_eur) FROM commissions WHERE ambassador_id=?", user_id)
    matured = one("SELECT SUM(amount_eur) FROM commissions WHERE ambassador_id=? AND created_at <= ?",
                  user_id, matured_before)
    paid = one("SELECT SUM(amount_eur) FROM payouts WHERE ambassador_id=?", user_id)
    pending = one("SELECT SUM(amount_eur) FROM withdrawals WHERE user_id=? AND status='demande'", user_id)
    available = round(max(0.0, matured - paid - pending), 2)
    return {"earned": round(earned, 2), "paid": round(paid, 2), "pending": round(pending, 2),
            "waiting": round(max(0.0, earned - matured), 2), "available": available,
            "can_withdraw": available >= r["payout_min"] and available > 0, "min": r["payout_min"],
            "hold_days": r["hold_days"]}


def withdrawals(db: DB, user_id: int | None = None, status: str | None = None) -> list:
    q = "SELECT w.*, u.email FROM withdrawals w JOIN users u ON u.id = w.user_id WHERE 1=1"
    args: list = []
    if user_id is not None:
        q += " AND w.user_id=?"
        args.append(user_id)
    if status:
        q += " AND w.status=?"
        args.append(status)
    return db.conn.execute(q + " ORDER BY w.id DESC LIMIT 50", args).fetchall()


def request_withdrawal(cfg: Config, db: DB, user) -> float:
    """Demande de retrait de tout le solde disponible. L'administrateur valide le virement."""
    from . import notify

    if not user["affiliate_pct"]:
        raise AmbassadorError("Réservé aux ambassadeurs")
    iban = decrypt(cfg, user["payout_iban"])
    if not iban:
        raise AmbassadorError("Renseignez d'abord vos coordonnées bancaires")
    r = rules(cfg)
    if user["payout_set_at"]:
        free_at = datetime.fromisoformat(user["payout_set_at"]) + timedelta(hours=r["change_hold_hours"])
        if free_at > datetime.now(timezone.utc):
            raise AmbassadorError("Coordonnées bancaires modifiées récemment : retrait possible à partir du "
                                  f"{free_at.astimezone().strftime('%d/%m à %H:%M')} (sécurité)")
    if withdrawals(db, user["id"], "demande"):
        raise AmbassadorError("Un retrait est déjà en cours de validation")
    b = balance(cfg, db, user["id"])
    if not b["can_withdraw"]:
        raise AmbassadorError(f"Retrait possible à partir de {r['payout_min']:g} € disponibles")
    with db.tx() as c:
        c.execute("INSERT INTO withdrawals(user_id, amount_eur, holder, iban, status, created_at)"
                  " VALUES (?,?,?,?, 'demande', ?)", (user["id"], b["available"], user["payout_name"],
                                                       user["payout_iban"], now()))
    notify.notify(cfg, db, None, "💸 Demande de retrait",
                  f"{user['email']} : {b['available']:.2f} € à virer".replace(".", ","), "/resultats#retraits")
    return b["available"]


def settle(cfg: Config, db: DB, withdrawal_id: int, ok: bool, reason: str = "") -> None:
    """Décision de l'administrateur : virement fait (enregistré comme versement) ou refus motivé."""
    from . import mailer, notify

    w = db.conn.execute("SELECT * FROM withdrawals WHERE id=?", (withdrawal_id,)).fetchone()
    if w is None or w["status"] != "demande":
        raise AmbassadorError("Demande introuvable ou déjà traitée")
    user = db.user(w["user_id"])
    amount = f"{w['amount_eur']:.2f} €".replace(".", ",")
    with db.tx() as c:
        c.execute("UPDATE withdrawals SET status=?, reason=?, done_at=? WHERE id=?",
                  ("vire" if ok else "refuse", reason[:300], now(), withdrawal_id))
        if ok:
            c.execute("INSERT INTO payouts(ambassador_id, amount_eur, created_at) VALUES (?,?,?)",
                      (w["user_id"], w["amount_eur"], now()))
    if ok:
        notify.notify(cfg, db, user["id"], "💸 Virement envoyé", f"{amount} sont en route vers votre compte.",
                      "/ambassadeurs/espace")
        mailer.send(cfg, user["email"], f"Virement de {amount} envoyé", mailer.layout("Votre virement est parti", [
            f"Nous venons de vous virer {amount} de commissions d'ambassadeur "
            f"({mask_iban(decrypt(cfg, w['iban']))}).", "Il arrive en général sous 1 à 2 jours ouvrés."]),
            f"Virement de {amount} envoyé.")
    else:
        notify.notify(cfg, db, user["id"], "Retrait refusé", (reason or "Écrivez à l'assistant pour en savoir plus.")[:180],
                      "/ambassadeurs/espace")


def admin_withdrawals(cfg: Config, db: DB) -> list[dict]:
    """Demandes en attente, avec l'IBAN en clair (administrateur seulement)."""
    out = []
    for w in withdrawals(db, status="demande"):
        out.append({"id": w["id"], "email": w["email"], "amount": w["amount_eur"], "holder": w["holder"],
                    "iban": decrypt(cfg, w["iban"]), "created_at": w["created_at"]})
    return out
