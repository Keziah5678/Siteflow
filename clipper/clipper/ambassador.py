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
4. Coordonnées de paiement (titulaire + IBAN, mot de passe exigé, 5 essais par heure) : IBAN vérifié
   (clé de contrôle), chiffré dans la base (clé tirée de `secret.key`), puis **validé par l'administrateur**
   (`users.payout_ok`) ; tant qu'il ne l'est pas, l'argent reste en attente. Un changement d'IBAN remet
   la validation à zéro, prévient l'ambassadeur par e-mail et bloque les retraits `payout_change_hold_hours` h.
5. Commissions (`accrue`, à chaque passage du planificateur) : une par **paiement réel** du filleul =
   facture Stripe payée (`commission_lines.invoice_id` unique, jamais comptée deux fois), montant
   réellement payé × pourcentage. Un mois offert (facture à 0 €) ne rapporte rien. Seulement les
   paiements faits après la nomination de l'ambassadeur, pendant `growth.ambassador_months` mois
   (0 = tant que le filleul reste abonné). Pas de commission sur un filleul qui a déjà valu un mois
   offert de parrainage.
6. Une commission est retirable tout de suite (ou `payout_hold_days` jours après le paiement si réglé).
   Remboursement (même partiel) ou contestation, à n'importe quel moment → commission annulée ; si elle a déjà
   été versée, le montant est déduit des gains suivants (le solde disponible ne descend jamais sous 0). « Retirer » (dès
   `payout_min_eur` €) crée une demande (une seule à la fois, garantie par la base) ; l'administrateur
   voit l'IBAN et les filleuls concernés, fait le virement depuis sa banque puis touche « Virement fait »
   (ou refuse avec un motif). L'ambassadeur est prévenu dans les deux cas.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from typing import Callable

from . import accounts, growth
from .config import Config
from .db import DB, now
from .log import get_logger

log = get_logger("ambassadeurs")

PLATFORMS = {"tiktok": "TikTok", "youtube": "YouTube"}
CHECKS_PER_DAY = 10
REVIEW_AFTER = 3  # code toujours invisible après 3 essais : l'équipe vérifie à la main (jamais bloqué)
RETRY_DAYS = 30  # après un refus, nouvelle candidature possible au bout de 30 jours
_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


class AmbassadorError(ValueError):
    """Message lisible par le candidat."""


class ProfileUnavailable(Exception):
    """Le profil n'a pas pu être lu (blocage, réseau, quota) : examen par l'administrateur."""


# --- Réglages ----------------------------------------------------------------------------

def conditions_text(min_followers: int, min_videos: int) -> str:
    """Conditions affichées aux candidats (« sans nombre d'abonnés requis » quand le seuil vaut 0)."""
    fol = (f"au moins {min_followers:,} abonnés".replace(",", " ") if min_followers
           else "sans nombre d'abonnés requis")
    vid = f"au moins {min_videos} vidéo{'s' if min_videos > 1 else ''} publiée{'s' if min_videos > 1 else ''}" if min_videos else ""
    return f"{fol}, {vid}" if vid else fol


def rules(cfg: Config) -> dict:
    g = lambda k, d: cfg.get(f"growth.{k}", d)  # noqa: E731
    r = {
        "auto": bool(g("ambassador_auto", True)),
        "pct": float(g("ambassador_pct", 25) or 0),
        "months": int(g("ambassador_months", 0) or 0),  # 0 = tant que le filleul reste abonné
        "min_followers": int(g("ambassador_min_followers", 0) or 0),  # 0 = aucun minimum
        "min_videos": int(g("ambassador_min_videos", 0) or 0),  # 0 = aucun minimum
        "payout_min": float(g("payout_min_eur", 0) or 0),  # 0 = pas de minimum
        "hold_days": int(g("payout_hold_days", 0) or 0),  # 0 = retirable tout de suite
        "change_hold_hours": int(g("payout_change_hold_hours", 72) or 0),
    }
    r["conditions"] = conditions_text(r["min_followers"], r["min_videos"])
    return r


def duration_text(cfg: Config) -> str:
    months = rules(cfg)["months"]
    return f"pendant {months} mois" if months else "tant qu'il reste abonné"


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
        r = httpx.get(f"https://www.tiktok.com/@{handle}?lang=fr&_={int(time.time())}", headers=headers, timeout=25, follow_redirects=True,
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
                return {"exists": True, "id": str(user.get("id") or user.get("secUid") or ""),
                        "name": user.get("nickname", ""), "bio": user.get("signature", ""),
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


def code_in_bio(code: str, bio: str) -> bool:
    """Le code est-il dans la bio ? Tolérant : majuscules, espaces, tirets, emoji, « CLIPPER » oublié
    (TikTok et YouTube réécrivent parfois la ponctuation ; les 6 caractères suffisent à prouver)."""
    flat = re.sub(r"[^a-z0-9]", "", (bio or "").lower())
    tail = re.sub(r"[^a-z0-9]", "", (code or "").lower()).removeprefix("clipper")
    return len(tail) >= 6 and tail in flat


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


def _taken(db: DB, platform: str, handle: str, user_id: int, account_id: str = "") -> bool:
    """Compte déjà celui d'un autre ambassadeur (même pseudo, ou même identifiant interne : une chaîne
    YouTube peut être donnée par son @nom ou par son UC…, un compte TikTok peut changer de pseudo)."""
    return db.conn.execute(
        "SELECT 1 FROM ambassador_apps WHERE platform=? AND user_id<>? AND status IN ('acceptee', 'verif')"
        " AND (lower(handle)=lower(?) OR (?<>'' AND account_id=?))",
        (platform, user_id, handle, account_id, account_id)).fetchone() is not None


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
    tries = (app["checks"] or 0) if (app["checks_day"] or "") == today else 0
    if tries >= CHECKS_PER_DAY:  # on ne laisse jamais un candidat bloqué : l'équipe regarde son profil
        return _to_review(cfg, db, app, user, f"Code non retrouvé après {tries} vérifications")
    _set(db, app["id"], checks=tries + 1, checks_day=today)
    r = rules(cfg)
    label = PLATFORMS[app["platform"]]
    try:
        prof = FETCHERS[app["platform"]](cfg, db, app["handle"])
    except ProfileUnavailable as exc:
        log.warning("Candidature %s : profil illisible (%s)", app["id"], exc)
        return _to_review(cfg, db, app, user, f"Profil {label} illisible automatiquement ({exc})")
    if not prof.get("exists"):
        return {"status": "code", "message": f"Compte {label} introuvable : vérifiez le lien de votre profil."}
    if not code_in_bio(app["code"], prof.get("bio") or ""):
        if tries + 1 >= REVIEW_AFTER:  # TikTok met parfois plusieurs heures à montrer la nouvelle bio
            return _to_review(cfg, db, app, user, f"Code non retrouvé dans la bio après {tries + 1} vérifications"
                              f" (bio lue : « {(prof.get('bio') or '')[:120]} »)")
        where = "votre bio TikTok" if app["platform"] == "tiktok" else "la description de votre chaîne YouTube"
        return {"status": "code", "message": f"Code {app['code']} pas encore visible dans {where}. Enregistrez-le, "
                                             "attendez 2 minutes puis réessayez (au bout de 3 essais, l'équipe "
                                             "vérifie à la main)."}
    account_id = str(prof.get("id") or "")[:80]
    _set(db, app["id"], followers=prof.get("followers", 0), videos=prof.get("videos", 0),
         name=(prof.get("name") or "")[:120], account_id=account_id)
    if _taken(db, app["platform"], app["handle"], user["id"], account_id):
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
    db.update_user(user["id"], affiliate_pct=r["pct"], affiliate_since=user["affiliate_since"] or now())
    _set(db, app_id, status="acceptee", reason="")
    notify.notify(cfg, db, user["id"], "🤝 Bienvenue chez les ambassadeurs !",
                  "Votre lien personnel est prêt dans votre espace ambassadeur.", "/ambassadeurs/espace")
    notify.notify(cfg, db, None, "🤝 Nouvel ambassadeur",
                  f"{user['email']} ({PLATFORMS[app['platform']]} {app['handle']}, {app['followers']} abonnés)",
                  "/resultats#ambassadeurs")
    code = growth.ref_code(db, db.user(user["id"]))
    mailer.ambassador_welcome(cfg, user, PLATFORMS[app["platform"]], r["pct"], duration_text(cfg),
                              f"{mailer.site_url()}/r/{code}")
    return {"status": "acceptee", "message": "Compte vérifié : vous êtes ambassadeur Clipper !"}


def appoint(cfg: Config, db: DB, user_id: int) -> float:
    """L'équipe nomme directement le compte ambassadeur (abonnement offert) : commission des règles,
    candidature en cours marquée acceptée. Renvoie le pourcentage."""
    user = db.user(user_id)
    if user["is_admin"]:
        raise AmbassadorError("L'administrateur ne peut pas être ambassadeur")
    pct = float(user["affiliate_pct"] or rules(cfg)["pct"])
    db.update_user(user_id, affiliate_pct=pct, affiliate_since=user["affiliate_since"] or now())
    app = application(db, user_id)
    if app and app["status"] != "acceptee":
        _set(db, app["id"], status="acceptee", reason="Nommé par l'équipe")
    growth.ref_code(db, db.user(user_id))
    return pct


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


_pw_failures: dict[int, list[float]] = {}  # mauvais mots de passe au formulaire bancaire, par compte
PW_MAX_FAILURES = 5


def set_payout(cfg: Config, db: DB, user, name: str, iban: str, password: str) -> str:
    """Enregistre titulaire + IBAN (mot de passe exigé), à faire valider par l'administrateur."""
    from . import mailer, notify

    if not user["affiliate_pct"]:
        raise AmbassadorError("Réservé aux ambassadeurs")
    recent = [t for t in _pw_failures.get(user["id"], []) if t > time.time() - 3600]
    _pw_failures[user["id"]] = recent
    if len(recent) >= PW_MAX_FAILURES:
        raise AmbassadorError("Trop d'essais : réessayez dans une heure")
    if not accounts.check_password(password or "", user["pw_hash"]):
        recent.append(time.time())
        raise AmbassadorError("Mot de passe incorrect")
    _pw_failures.pop(user["id"], None)
    name = re.sub(r"\s+", " ", (name or "").strip())
    if not 3 <= len(name) <= 80:
        raise AmbassadorError("Indiquez le nom du titulaire du compte, comme sur votre RIB")
    iban = clean_iban(iban)
    old = decrypt(cfg, user["payout_iban"])
    if old == iban and name == (user["payout_name"] or ""):
        return mask_iban(iban)  # rien ne change : la validation déjà donnée reste
    first = not user["payout_iban"]
    db.update_user(user["id"], payout_name=name, payout_iban=encrypt(cfg, iban), payout_ok=0,
                   payout_set_at=None if first else now())  # date d'un CHANGEMENT (pas la première saisie)
    notify.notify(cfg, db, None, "🏦 Coordonnées bancaires à valider",
                  f"{user['email']} : {name}, {mask_iban(iban)}", "/resultats#comptes-bancaires")
    if not first:
        mailer.send(cfg, user["email"], "Vos coordonnées bancaires Clipper ont changé", mailer.layout(
            "Coordonnées bancaires modifiées", [
                f"Le compte qui reçoit vos commissions d'ambassadeur est maintenant {mask_iban(iban)}.",
                "Par sécurité, il doit être validé par l'équipe et les retraits sont suspendus quelques jours.",
                "Ce n'est pas vous ? Changez votre mot de passe et écrivez tout de suite à l'assistant Clipper."]),
            f"Vos coordonnées bancaires Clipper ont changé ({mask_iban(iban)}).")
    return mask_iban(iban)


def payout_accounts_pending(cfg: Config, db: DB) -> list[dict]:
    """Coordonnées bancaires en attente de validation (administrateur)."""
    rows = db.conn.execute("SELECT * FROM users WHERE affiliate_pct > 0 AND payout_iban IS NOT NULL AND payout_ok = 0"
                           " ORDER BY id").fetchall()
    out = []
    for u in rows:
        app = db.conn.execute("SELECT platform, handle, name FROM ambassador_apps WHERE user_id=? AND status='acceptee'"
                              " ORDER BY id DESC LIMIT 1", (u["id"],)).fetchone()
        out.append({"id": u["id"], "email": u["email"], "holder": u["payout_name"],
                    "iban": decrypt(cfg, u["payout_iban"]), "changed": bool(u["payout_set_at"]),
                    "account": f"{PLATFORMS[app['platform']]} {app['handle']} ({app['name'] or 'sans nom'})" if app else ""})
    return out


def validate_payout_account(cfg: Config, db: DB, user_id: int, ok: bool, reason: str = "") -> None:
    from . import notify

    user = db.user(user_id)
    if user is None or not user["payout_iban"]:
        raise AmbassadorError("Coordonnées introuvables")
    if ok:
        db.update_user(user_id, payout_ok=1)
        notify.notify(cfg, db, user_id, "🏦 Compte bancaire validé",
                      "Vous pouvez retirer vos gains disponibles quand vous voulez.", "/ambassadeurs/espace")
    else:
        db.update_user(user_id, payout_ok=0, payout_iban=None, payout_name=None)
        notify.notify(cfg, db, user_id, "Coordonnées bancaires refusées",
                      (reason or "Vérifiez le titulaire et l'IBAN, puis enregistrez-les à nouveau.")[:180],
                      "/ambassadeurs/espace")


# --- Commissions : une par paiement réel du filleul ---------------------------------------

def _ts(value) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(value), timezone.utc) if value else None
    except (TypeError, ValueError):
        return None


def accrue(cfg: Config, db: DB, at: datetime | None = None) -> int:
    """Relit les factures payées des filleuls (Stripe) et ajoute une commission par paiement. Idempotent."""
    from . import billing

    if not billing.enabled():
        return 0
    at = at or datetime.now(timezone.utc)
    r = rules(cfg)
    rows = db.conn.execute(
        "SELECT f.id, f.stripe_customer, f.activated_at, a.id AS amb_id, a.affiliate_pct AS pct,"
        " a.affiliate_since AS since FROM users f JOIN users a ON a.id = f.referred_by"
        " WHERE a.affiliate_pct > 0 AND f.stripe_customer IS NOT NULL AND f.id <> a.id").fetchall()
    added = 0
    for f in rows:
        if db.conn.execute("SELECT 1 FROM rewards WHERE kind='parrain' AND other_id=?", (f["id"],)).fetchone():
            continue  # ce filleul a déjà valu un mois offert à son parrain : pas de double récompense
        try:
            invoices = billing.stripe_request("GET", "/invoices", {"customer": f["stripe_customer"], "status": "paid",
                                                                    "limit": 100}).get("data", [])
        except Exception as exc:  # noqa: BLE001 — Stripe indisponible : on réessaiera au prochain passage
            log.warning("Factures du filleul %s : %s", f["id"], exc)
            continue
        since = datetime.fromisoformat(f["since"]) if f["since"] else None
        start = datetime.fromisoformat(f["activated_at"]) if f["activated_at"] else None
        for inv in invoices:
            paid_at = _ts((inv.get("status_transitions") or {}).get("paid_at")) or _ts(inv.get("created"))
            paid = (int(inv.get("amount_paid") or 0) - int(inv.get("post_payment_credit_notes_amount") or 0)) / 100
            if (not inv.get("id") or paid_at is None or paid <= 0 or (inv.get("currency") or "eur") != "eur"
                    or inv.get("customer", f["stripe_customer"]) != f["stripe_customer"] or paid_at > at):
                continue
            if since and paid_at < since:
                continue  # payé avant que le parrain devienne ambassadeur
            if r["months"] and start and paid_at > start + timedelta(days=round(r["months"] * 30.44)):
                continue
            amount = round(paid * float(f["pct"]) / 100, 2)
            with db.tx() as c:
                cur = c.execute(
                    "INSERT OR IGNORE INTO commission_lines(ambassador_id, referee_id, invoice_id, paid_eur, pct,"
                    " amount_eur, paid_at, created_at) VALUES (?,?,?,?,?,?,?,?)",
                    (f["amb_id"], f["id"], inv["id"], paid, float(f["pct"]), amount, paid_at.isoformat(), now()))
                added += cur.rowcount
    cancel_refunded(cfg, db, at)
    return added


def cancel_refunded(cfg: Config, db: DB, at: datetime | None = None) -> int:
    """Un paiement remboursé (même en partie) ou contesté annule sa commission, quelle que soit sa date :
    se faire rembourser par un second compte ne rapporte jamais rien. Déjà versée, elle est déduite des
    gains suivants (disponible = gagné − versé, jamais sous 0)."""
    from . import automation, billing, notify

    refs = db.conn.execute("SELECT DISTINCT l.referee_id, l.ambassador_id, u.stripe_customer, u.email"
                           " FROM commission_lines l JOIN users u ON u.id = l.referee_id"
                           " WHERE l.status='ok' AND u.stripe_customer IS NOT NULL").fetchall()
    cancelled = 0
    for ref in refs:
        try:
            charges = billing.stripe_request("GET", "/charges", {"customer": ref["stripe_customer"], "limit": 100})
        except Exception as exc:  # noqa: BLE001 — Stripe indisponible : on réessaiera au prochain passage
            log.warning("Remboursements du filleul %s : %s", ref["referee_id"], exc)
            continue
        bad = [_ts(c.get("created")) for c in charges.get("data", [])
               if (c.get("amount_refunded") or 0) > 0 or c.get("disputed") or c.get("refunded")]
        n = 0
        for when in filter(None, bad):  # la facture est payée par ce paiement : même moment, à 3 jours près
            with db.tx() as c:
                cur = c.execute(
                    "UPDATE commission_lines SET status='annulee', reason='Paiement remboursé ou contesté'"
                    " WHERE referee_id=? AND status='ok' AND paid_at BETWEEN ? AND ?",
                    (ref["referee_id"], (when - timedelta(days=3)).isoformat(), (when + timedelta(days=3)).isoformat()))
                n += cur.rowcount
        if n:
            cancelled += n
            automation.admin_alert(cfg, db, f"commission-annulee:{ref['referee_id']}", "↩️ Commission annulée",
                                   f"Paiement de {ref['email']} remboursé ou contesté : la commission de son "
                                   "ambassadeur est retirée (déduite de ses prochains gains si déjà versée).",
                                   "/resultats#ambassadeurs", every_hours=24)
            notify.notify(cfg, db, ref["ambassador_id"], "Commission annulée",
                          "Un de vos filleuls a été remboursé : la commission de ce paiement est retirée.",
                          "/ambassadeurs/espace")
    return cancelled


# --- Solde et retraits ---------------------------------------------------------------------

def balance(cfg: Config, db: DB, user_id: int, at: datetime | None = None) -> dict:
    at = at or datetime.now(timezone.utc)
    r = rules(cfg)
    one = lambda q, *a: float(db.conn.execute(q, a).fetchone()[0] or 0)  # noqa: E731
    matured_before = (at - timedelta(days=r["hold_days"])).isoformat()
    earned = one("SELECT SUM(amount_eur) FROM commission_lines WHERE ambassador_id=? AND status='ok'", user_id)
    matured = one("SELECT SUM(amount_eur) FROM commission_lines WHERE ambassador_id=? AND status='ok' AND paid_at <= ?",
                  user_id, matured_before)
    paid = one("SELECT SUM(amount_eur) FROM payouts WHERE ambassador_id=?", user_id)
    pending = one("SELECT SUM(amount_eur) FROM withdrawals WHERE user_id=? AND status='demande'", user_id)
    user = db.user(user_id)
    account_ok = bool(user and user["payout_ok"] and user["payout_iban"])
    ready = round(max(0.0, matured - paid - pending), 2)  # commission remboursée déjà versée : déduite ici
    available = ready if account_ok else 0.0
    return {"earned": round(earned, 2), "paid": round(paid, 2), "pending": round(pending, 2),
            "waiting": round(max(0.0, earned - matured), 2), "available": available,
            "locked": 0.0 if account_ok else ready, "account_ok": account_ok,
            "can_withdraw": account_ok and available >= r["payout_min"] and available > 0, "min": r["payout_min"],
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
    if not user["payout_ok"]:
        raise AmbassadorError("Vos coordonnées bancaires sont en cours de validation par l'équipe")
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
        raise AmbassadorError(f"Retrait possible à partir de {r['payout_min']:g} € disponibles" if r["payout_min"]
                              else "Aucun gain disponible pour l'instant")
    try:
        with db.tx() as c:
            c.execute("INSERT INTO withdrawals(user_id, amount_eur, holder, iban, status, created_at)"
                      " VALUES (?,?,?,?, 'demande', ?)", (user["id"], b["available"], user["payout_name"],
                                                           user["payout_iban"], now()))
    except sqlite3.IntegrityError:  # deux demandes au même instant : la base n'en garde qu'une
        raise AmbassadorError("Un retrait est déjà en cours de validation") from None
    notify.notify(cfg, db, None, "💸 Demande de retrait",
                  f"{user['email']} : {b['available']:.2f} € à virer".replace(".", ","), "/resultats#retraits")
    return b["available"]


def settle(cfg: Config, db: DB, withdrawal_id: int, ok: bool, reason: str = "") -> None:
    """Décision de l'administrateur : virement fait (enregistré comme versement) ou refus motivé."""
    from . import mailer, notify

    with db.tx() as c:  # une seule décision par demande, même en cas de double clic
        cur = c.execute("UPDATE withdrawals SET status=?, reason=?, done_at=? WHERE id=? AND status='demande'",
                        ("vire" if ok else "refuse", reason[:300], now(), withdrawal_id))
        if cur.rowcount != 1:
            raise AmbassadorError("Demande introuvable ou déjà traitée")
        w = c.execute("SELECT * FROM withdrawals WHERE id=?", (withdrawal_id,)).fetchone()
        if ok:
            c.execute("INSERT INTO payouts(ambassador_id, amount_eur, created_at) VALUES (?,?,?)",
                      (w["user_id"], w["amount_eur"], now()))
    user = db.user(w["user_id"])
    amount = f"{w['amount_eur']:.2f} €".replace(".", ",")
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
    """Demandes en attente, avec l'IBAN en clair et les paiements de filleuls qui les justifient."""
    out = []
    for w in withdrawals(db, status="demande"):
        refs = db.conn.execute(
            "SELECT u.email, COUNT(*) AS n, SUM(l.amount_eur) AS total FROM commission_lines l"
            " JOIN users u ON u.id = l.referee_id WHERE l.ambassador_id=? AND l.status='ok'"
            " GROUP BY l.referee_id ORDER BY total DESC", (w["user_id"],)).fetchall()
        out.append({"id": w["id"], "email": w["email"], "amount": w["amount_eur"], "holder": w["holder"],
                    "iban": decrypt(cfg, w["iban"]), "created_at": w["created_at"],
                    "referees": [{"email": r["email"], "n": r["n"], "total": round(r["total"] or 0, 2)} for r in refs]})
    return out


def forget(db: DB, user_id: int) -> None:
    """Suppression du compte : candidature, IBAN et demandes en cours effacés (les montants versés restent)."""
    with db.tx() as c:
        c.execute("DELETE FROM ambassador_apps WHERE user_id=?", (user_id,))
        c.execute("UPDATE withdrawals SET iban=NULL, holder=NULL,"
                  " status=CASE WHEN status='demande' THEN 'refuse' ELSE status END WHERE user_id=?", (user_id,))
