"""E-mails aux clients : depuis le Gmail de l'administrateur (Composio, voir `composio.py`) s'il est
relié, sinon par Resend (https://resend.com).

Clé `RESEND_API_KEY` (Réglages → « E-mails »). Expéditeur dans `email.from` : tant que le nom de domaine
n'est pas vérifié chez Resend, seule l'adresse de test `onboarding@resend.dev` est acceptée, et elle n'écrit
qu'à l'adresse du compte Resend. Un e-mail raté n'arrête jamais rien : on l'écrit dans le journal.
"""
from __future__ import annotations

import hashlib
import hmac
import html
import os
import time

import httpx

from . import composio
from .config import Config
from .log import get_logger

log = get_logger("e-mails")

API = "https://api.resend.com/emails"
DEFAULT_FROM = "Clipper <onboarding@resend.dev>"
RESET_HOURS = 1


def key() -> str | None:
    return os.environ.get("RESEND_API_KEY", "").strip() or None


def via(cfg: Config | None = None) -> str | None:
    """Moyen d'envoi : « gmail » (Composio) en priorité, sinon « resend », sinon None."""
    if composio.enabled() and (cfg is None or cfg.get("email.via", "") != "resend"):
        return "gmail"
    return "resend" if key() else None


def enabled(cfg: Config | None = None) -> bool:
    return via(cfg) is not None


def sender(cfg: Config) -> str:
    return str(cfg.get("email.from", "") or DEFAULT_FROM).strip()


def site_url() -> str:
    if os.environ.get("PUBLIC_URL"):
        return os.environ["PUBLIC_URL"].rstrip("/")
    if os.environ.get("RAILWAY_PUBLIC_DOMAIN"):
        return "https://" + os.environ["RAILWAY_PUBLIC_DOMAIN"]
    return "http://127.0.0.1:8765"


def send(cfg: Config, to: str, subject: str, body_html: str, text: str, raise_errors: bool = False) -> bool:
    """Envoie un e-mail. Renvoie True s'il est parti ; sinon journalise (ou lève si `raise_errors`)."""
    how = via(cfg)
    if how is None or not to or "@" not in to:
        return False
    try:
        if how == "gmail":
            composio.send_email(cfg, to, subject, body_html)
            return True
        r = httpx.post(API, headers={"Authorization": f"Bearer {key()}"}, timeout=20, json={
            "from": sender(cfg), "to": [to], "subject": subject, "html": body_html, "text": text,
        })
        if r.status_code >= 300:
            try:
                msg = r.json().get("message") or r.text
            except ValueError:
                msg = r.text
            raise RuntimeError(f"Resend a refusé l'e-mail ({r.status_code}) : {msg[:300]}")
        return True
    except Exception as exc:  # noqa: BLE001 — un e-mail raté ne bloque jamais le reste
        log.warning("E-mail « %s » non envoyé : %s", subject, exc)
        if raise_errors:
            raise
        return False


def layout(title: str, paragraphs: list[str], button: tuple[str, str] | None = None) -> str:
    """Mise en page simple, lisible sur téléphone et dans tous les logiciels de messagerie."""
    paras = "".join(f'<p style="margin:0 0 16px;font-size:16px;line-height:1.5;color:#2b2140">{p}</p>' for p in paragraphs)
    btn = ""
    if button:
        label, url = button
        btn = (f'<p style="margin:24px 0"><a href="{html.escape(url)}" style="display:inline-block;background:#FFC23D;'
               f'color:#12052B;font-weight:700;text-decoration:none;padding:14px 26px;border-radius:999px;font-size:16px">'
               f'{html.escape(label)}</a></p>')
    return (
        '<!DOCTYPE html><html lang="fr"><body style="margin:0;background:#f4f1fb;font-family:-apple-system,Segoe UI,Roboto,Arial,sans-serif">'
        '<div style="max-width:560px;margin:0 auto;padding:28px 18px">'
        '<div style="font-size:22px;font-weight:800;color:#12052B;margin-bottom:18px">Clipper <span style="color:#FFC23D">/</span></div>'
        '<div style="background:#fff;border-radius:18px;padding:28px 24px">'
        f'<h1 style="margin:0 0 16px;font-size:22px;color:#12052B">{html.escape(title)}</h1>{paras}{btn}</div>'
        '<p style="font-size:12px;color:#7a7090;margin:18px 4px">Vous recevez cet e-mail parce que vous avez un compte Clipper. '
        f'Une question ? Répondez depuis l\'<a href="{site_url()}/assistant" style="color:#7B2FF7">assistant Clipper</a>.</p>'
        '</div></body></html>'
    )


# --- E-mails envoyés par l'application ---------------------------------------------------

def welcome(cfg: Config, user, plan_name: str = "") -> bool:
    url = site_url() + "/"
    offer = f" à l'offre <strong>{html.escape(plan_name)}</strong>" if plan_name else ""
    body = layout("Bienvenue sur Clipper 🎬", [
        f"Merci pour votre abonnement{offer} : il est actif.",
        "Importez une vidéo depuis votre téléphone ou votre ordinateur : l'IA repère les meilleurs moments, "
        "les découpe en 16:9 ou en vertical avec sous-titres, et vous n'avez plus qu'à publier.",
    ], ("Importer ma première vidéo", url))
    text = (f"Bienvenue sur Clipper !\n\nVotre abonnement est actif. Importez une vidéo : l'IA repère les meilleurs "
            f"moments et prépare vos clips.\n\n{url}")
    return send(cfg, user["email"], "Bienvenue sur Clipper : votre abonnement est actif", body, text)


def clips_ready(cfg: Config, user, video_title: str, n: int, video_id: str) -> bool:
    url = f"{site_url()}/video/{video_id}"
    s = "s" if n > 1 else ""
    title = video_title[:80] or "votre vidéo"
    body = layout(f"{n} clip{s} prêt{s} ✅", [
        f"Les clips de « {html.escape(title)} » sont prêts.",
        "Ouvrez-les pour les regarder, puis publiez-les sur TikTok, YouTube ou Instagram en un toucher.",
    ], (f"Voir mes clip{s}", url))
    text = f"{n} clip{s} prêt{s} pour « {title} ».\n\nVoir les clips : {url}"
    return send(cfg, user["email"], f"✅ {n} clip{s} prêt{s} : « {title[:50]} »", body, text)


def _table(title: str, rows: dict) -> str:
    cells = "".join(
        f'<tr><td style="padding:7px 0;color:#5b5170;font-size:15px">{html.escape(str(k))}</td>'
        f'<td style="padding:7px 0;text-align:right;font-weight:700;color:#12052B;font-size:15px">'
        f'{html.escape(str(v).replace(".", ","))}</td></tr>' for k, v in rows.items())
    return (f'<h2 style="margin:22px 0 6px;font-size:17px;color:#7B2FF7">{html.escape(title)}</h2>'
            f'<table style="width:100%;border-collapse:collapse">{cells}</table>')


def admin_recap(cfg: Config, to: str, day_label: str, day: dict, money: dict, todo: dict) -> bool:
    """Récap du soir envoyé à l'administrateur."""
    waiting = {k: v for k, v in todo.items() if v}
    todo_html = _table("À faire", waiting) if waiting else (
        '<h2 style="margin:22px 0 6px;font-size:17px;color:#7B2FF7">À faire</h2>'
        '<p style="margin:0;font-size:15px;color:#2b2140">Rien ne vous attend : tout est à jour ✓</p>')
    url = site_url() + "/resultats"
    body = layout(f"Votre journée Clipper · {day_label}", [
        "Voici ce qui s'est passé aujourd'hui sur Clipper."
    ], ("Ouvrir les résultats", url)).replace(
        '<p style="margin:24px 0"><a', _table("Aujourd'hui", day) + _table("Votre business", money) + todo_html
        + '<p style="margin:24px 0"><a', 1)
    lines = [f"Votre journée Clipper · {day_label}", ""]
    for title, rows in (("Aujourd'hui", day), ("Votre business", money), ("À faire", waiting)):
        lines += [title] + [f"- {k} : {v}" for k, v in rows.items()] + [""]
    lines.append(url)
    n = sum(waiting.values()) if waiting else 0
    subject = f"📊 Clipper · {day_label}" + (f" · {n} chose{'s' if n > 1 else ''} à faire" if n else "")
    return send(cfg, to, subject, body, "\n".join(lines))


def ambassador_welcome(cfg: Config, user, platform: str, pct: float, duration: str, ref_url: str) -> bool:
    """Bienvenue d'un ambassadeur accepté : son lien, comment gagner, comment retirer."""
    espace = f"{site_url()}/ambassadeurs/espace"
    body = layout("Bienvenue chez les ambassadeurs Clipper 🤝", [
        f"Votre compte {html.escape(platform)} est vérifié : vous êtes ambassadeur. Vous touchez "
        f"<strong>{pct:g} %</strong> de chaque paiement d'un créateur abonné grâce à vous, {html.escape(duration)}.",
        f'Votre lien personnel : <a href="{html.escape(ref_url)}" style="color:#7B2FF7;font-weight:700">'
        f"{html.escape(ref_url)}</a>",
        "<strong>Pour vos premiers gains :</strong><br>1. Mettez ce lien dans votre bio.<br>"
        "2. Montrez un vrai avant / après : votre vidéo longue, puis les clips que Clipper en a tirés.<br>"
        "3. Répondez aux commentaires qui demandent « c'est quoi l'appli ? » en renvoyant vers votre bio.",
        "Vos filleuls, vos gains et le bouton « Retirer » sont dans votre espace ambassadeur. Pensez à y "
        "renseigner vos coordonnées bancaires : sans elles, l'argent reste en attente.",
        "Vous pouvez retirer le code de vérification de votre bio.",
    ], ("Mon espace ambassadeur", espace))
    text = (f"Bienvenue chez les ambassadeurs Clipper !\n\nVous touchez {pct:g} % de chaque paiement d'un créateur "
            f"abonné grâce à vous, {duration}.\nVotre lien : {ref_url}\n\nVos gains et vos retraits : {espace}")
    return send(cfg, user["email"], "Vous êtes ambassadeur Clipper 🤝", body, text)


def gift_welcome(cfg: Config, user, plan_name: str, until: str, password: str | None, ref_url: str,
                 amb_pct: float = 0) -> bool:
    """Abonnement offert par l'équipe (et titre d'ambassadeur s'il est nommé)."""
    login = f"{site_url()}/login"
    paras = [f"Bonne nouvelle : l'équipe Clipper vous offre l'offre <strong>{html.escape(plan_name)}</strong> "
             f"jusqu'au <strong>{html.escape(until)}</strong>. Elle est active dès maintenant, sans rien à payer, "
             "et s'arrêtera toute seule à cette date (aucun prélèvement ensuite)."]
    if amb_pct:
        paras.append(f"Votre compte est aussi passé <strong>ambassadeur Clipper</strong> 🤝 : vous touchez "
                     f"<strong>{amb_pct:g} %</strong> de chaque paiement d'un créateur abonné grâce à votre lien.")
    paras.append(f'Votre lien personnel : <a href="{html.escape(ref_url)}" style="color:#7B2FF7;font-weight:700">'
                 f"{html.escape(ref_url)}</a>")
    if password:
        paras.append(f"Votre compte est prêt. Identifiant : <strong>{html.escape(user['email'])}</strong><br>"
                     f"Mot de passe provisoire : <strong>{html.escape(password)}</strong><br>"
                     "Changez-le après votre première connexion (Compte → Mot de passe).")
    title = "Votre abonnement offert est actif 🎁" + (" · Bienvenue ambassadeur" if amb_pct else "")
    body = layout(title, paras, ("Ouvrir Clipper", login))
    text = (f"L'équipe Clipper vous offre l'offre {plan_name} jusqu'au {until}.\n"
            + (f"Vous êtes aussi ambassadeur Clipper ({amb_pct:g} % de commission).\n" if amb_pct else "")
            + f"Votre lien : {ref_url}\n"
            + (f"Identifiant : {user['email']}\nMot de passe provisoire : {password}\n" if password else "")
            + f"\n{login}")
    subject = "🎁 Clipper vous offre l'offre " + plan_name + (" · vous êtes ambassadeur" if amb_pct else "")
    return send(cfg, user["email"], subject, body, text)


def referral_news(cfg: Config, user, title: str, message: str, url: str) -> bool:
    """Parrainage : un filleul s'inscrit ou s'abonne grâce au lien du client."""
    body = layout(title, [html.escape(message)], ("Voir mes parrainages", url))
    return send(cfg, user["email"], title, body, f"{message}\n\n{url}")


def password_reset(cfg: Config, user, link: str) -> bool:
    body = layout("Choisir un nouveau mot de passe", [
        "Vous avez demandé à changer le mot de passe de votre compte Clipper.",
        f"Ce lien marche pendant {RESET_HOURS} heure et une seule fois.",
        "Si vous n'avez rien demandé, ignorez cet e-mail : votre mot de passe actuel reste valable.",
    ], ("Choisir un nouveau mot de passe", link))
    text = (f"Pour choisir un nouveau mot de passe Clipper, ouvrez ce lien (valable {RESET_HOURS} h, une seule fois) :\n"
            f"{link}\n\nSi vous n'avez rien demandé, ignorez cet e-mail.")
    return send(cfg, user["email"], "Votre nouveau mot de passe Clipper", body, text)


def test_email(cfg: Config, to: str) -> bool:
    body = layout("Les e-mails de Clipper marchent ✓", [
        "Cet e-mail de test confirme que Clipper peut écrire à vos clients : bienvenue après le paiement, "
        "clips prêts, mot de passe oublié.",
    ])
    return send(cfg, to, "Test : les e-mails de Clipper marchent", body,
                "Cet e-mail de test confirme que Clipper peut écrire à vos clients.", raise_errors=True)


# --- Lien « mot de passe oublié » : signé, valable 1 h, à usage unique ---------------------
# La signature inclut l'empreinte du mot de passe actuel : une fois changé, le lien ne marche plus.

def reset_token(secret: bytes, user, now: float | None = None) -> str:
    exp = int((now or time.time()) + RESET_HOURS * 3600)
    sig = hmac.new(secret, f"reset.{user['id']}.{exp}.{user['pw_hash']}".encode(), hashlib.sha256).hexdigest()
    return f"{user['id']}.{exp}.{sig}"


def check_reset_token(secret: bytes, db, token: str, now: float | None = None):
    """Le compte si le lien est valide, sinon None."""
    parts = (token or "").split(".")
    if len(parts) != 3 or not parts[0].isdigit() or not parts[1].isdigit():
        return None
    if int(parts[1]) < (now or time.time()):
        return None
    user = db.user(int(parts[0]))
    if user is None or user["is_admin"]:
        return None
    expected = hmac.new(secret, f"reset.{parts[0]}.{parts[1]}.{user['pw_hash']}".encode(), hashlib.sha256).hexdigest()
    return user if hmac.compare_digest(expected, parts[2]) else None
