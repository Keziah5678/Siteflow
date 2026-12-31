"""Interface web locale : ajout d'URL, traitement, revue des clips, publication, statistiques.

Tout est enregistré dans SQLite au fil des clics. Les travaux longs (téléchargement,
découpe, upload) passent par la file de tâches de fond.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from urllib.parse import quote, quote_plus
import logging
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from starlette.concurrency import run_in_threadpool

from .. import (accounts, ambassador, analytics, assistant, automation, billing, bounds, business, captions, contest, framing, posts, webhook, cut, devices, growth, ingest, mailer, maintenance, notify, pipeline, publish, quota, results, reviews, selection, stats, thumbs, titles,
               watch, websub, youtube)
from .. import cookies as cookie_store
from .. import live, scenes, sheets
from ..bounds import fmt_duration
from ..config import Config, ConfigError
from ..db import DB, now
from ..log import get_logger
from . import auth
from ..transcript import fmt_ts
from .jobs import JobRunner

HERE = Path(__file__).resolve().parent

STATUS_LABELS = {
    "ajoutee": "En attente", "telechargee": "Téléchargée", "transcrite": "Transcrite",
    "selectionnee": "Clips choisis", "bornee": "Bornes calées", "titree": "Titres écrits",
    "decoupee": "Clips découpés", "en_revue": "À revoir", "attente_fichier": "Nouvelle vidéo",
    "enregistrement": "🔴 Live en cours",
}
CLIP_LABELS = {"candidat": "À décider", "valide": "Validé · en file", "rejete": "Rejeté",
               "hors_duree": "Rejet auto", "upload_en_cours": "Envoi en cours", "programme": "Programmé"}


def video_progress(status: str) -> int:
    """Avancement d'une vidéo dans le pipeline, en pourcentage (pour la barre de progression)."""
    from ..db import VIDEO_STEPS

    if status not in VIDEO_STEPS:
        return 0
    return round(100 * (VIDEO_STEPS.index(status) + 0.5) / len(VIDEO_STEPS))


# Étapes montrées au client pendant la création des clips (statut atteint → étape en cours).
PROGRESS_STEPS = ["Réception", "Écoute", "Choix des moments", "Montage"]


def criteria_rows(c) -> list[dict]:
    """Détail de la note d'un clip pour l'affichage : [{label, value, max}] (vide pour les anciens clips)."""
    from .. import selection as _sel

    try:
        crit = json.loads(c["criteria_json"] or "{}") if "criteria_json" in c.keys() else {}
    except ValueError:
        return []
    rows = [{"label": _sel.CRITERIA_LABELS[k], "value": crit[k], "max": top}
            for k, top in _sel.CRITERIA.items() if k in crit]
    if crit.get("bonus_son"):
        rows.append({"label": _sel.CRITERIA_LABELS["bonus_son"], "value": crit["bonus_son"], "max": None})
    return rows


def timings_text(raw: str | None) -> str:
    """« téléchargement 1 min 20 s · transcription 35 s · … » (journal de la vidéo, admin)."""
    import json as _json

    try:
        timings = _json.loads(raw or "{}")
    except ValueError:
        return ""

    def fmt(sec: float) -> str:
        sec = int(round(sec))
        return f"{sec // 60} min {sec % 60:02d} s" if sec >= 60 else f"{sec} s"

    parts = [f"{label} {fmt(sec)}" for label, sec in timings.items()]
    if len(parts) > 1:
        parts.append(f"total {fmt(sum(timings.values()))}")
    return " · ".join(parts)
_STEP_OF = {"ajoutee": 0, "telechargee": 1, "transcrite": 2, "selectionnee": 2, "bornee": 3, "titree": 3, "decoupee": 3}


def video_step(status: str) -> int:
    return _STEP_OF.get(status, 0)


def poster_url(v, clips) -> str | None:
    """Aperçu d'une vidéo : image tirée du fichier, sinon vignette YouTube, sinon miniature d'un clip."""
    if v["poster"]:
        return f"/media/frames/{v['poster']}"
    yt = youtube_thumb(v["id"], v["url"])
    if yt:
        return yt
    for c in clips:
        if c["thumb_path"] and c["status"] != "hors_duree" and Path(c["thumb_path"]).exists():
            return f"/media/thumbs/{Path(c['thumb_path']).name}"
    return None


def youtube_thumb(video_id: str, url: str | None) -> str | None:
    """Vignette publique de la vidéo YouTube d'origine (aucune pour un fichier envoyé)."""
    m = re.search(r"(?:v=|youtu\.be/|shorts/|live/)([\w-]{11})", url or "")
    if m:
        return f"https://i.ytimg.com/vi/{m.group(1)}/mqdefault.jpg"
    return None


def set_env_value(path: Path, name: str, value: str) -> None:
    """Écrit ou remplace NAME=valeur dans le fichier .env (créé au besoin)."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    pattern = re.compile(rf"^\s*{re.escape(name)}\s*=")
    for i, line in enumerate(lines):
        if pattern.match(line):
            lines[i] = f"{name}={value}"
            break
    else:
        lines.append(f"{name}={value}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


LOGIN_MAX_FAILURES = 8      # essais ratés tolérés…
LOGIN_WINDOW = 15 * 60      # …sur 15 minutes, par adresse IP et par e-mail


def create_app(cfg: Config) -> FastAPI:
    app = FastAPI(title="Clipper", docs_url=None, redoc_url=None)
    runner = JobRunner(cfg)
    runner.start()
    key = auth.secret_key(cfg.data_dir)

    boot = DB(cfg.db_path)
    accounts.ensure_admin(boot)
    boot.conn.close()

    def local_admin():
        """Usage local sans mot de passe : on est l'administrateur."""
        d = DB(cfg.db_path)
        user = d.user_by_email("admin")
        if not user:
            import secrets as _s
            d.add_user("admin", accounts.hash_password(_s.token_hex(16)), "", True)
            user = d.user_by_email("admin")
        return user

    @app.middleware("http")
    async def require_login(request: Request, call_next):
        # Anti-CSRF : une action (POST, PUT, DELETE) venue d'un autre site est refusée, même avec une session.
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = request.headers.get("origin")
            if origin and origin != "null":
                from urllib.parse import urlsplit
                host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").split(",")[0].strip()
                if urlsplit(origin).netloc.lower() != host.lower():
                    return JSONResponse({"error": "Requête refusée (autre site)"}, status_code=403)
        user = None
        if not auth.password():
            user = local_admin()
        else:
            uid = auth.check_token(key, request.cookies.get(auth.COOKIE))
            if uid is not None:
                d = DB(cfg.db_path)
                user = d.user(uid)
                if user is not None and not user["is_admin"]:
                    token = request.cookies.get(devices.COOKIE)
                    if not devices.session_ok(cfg, d, user, token):
                        if devices.never_registered(d, user["id"]):
                            # Compte ouvert avant la protection : cet appareil devient le sien.
                            token = token or devices.new_token()
                            devices.register(d, user["id"], token, request.headers.get("user-agent", ""))
                            request.state.user = user
                            return set_device(await call_next(request), token)
                        # Le compte est passé sur un autre appareil : cette session est fermée.
                        path = request.url.path
                        if auth.is_public(path) and path != "/":
                            request.state.user = None
                            resp = await call_next(request)
                        elif path.startswith("/api/"):
                            resp = JSONResponse({"error": "Votre compte est maintenant utilisé sur un autre appareil : "
                                                          "reconnectez-vous pour l'utiliser ici"}, status_code=401)
                        else:
                            resp = RedirectResponse("/login?e=3", status_code=303)
                        resp.delete_cookie(auth.COOKIE)
                        return resp
        request.state.user = user
        if user is None and not auth.is_public(request.url.path):
            if request.url.path.startswith("/api/"):
                return JSONResponse({"error": "Session expirée : reconnectez-vous"}, status_code=401)
            return RedirectResponse("/login", status_code=303)
        return await call_next(request)

    def client_ip(request: Request) -> str:
        return request.headers.get("x-forwarded-for", request.client.host if request.client else "").split(",")[0].strip()

    def visitor(request: Request) -> str:
        return analytics.visitor_id(str(key), client_ip(request), request.headers.get("user-agent", ""))

    def track(request: Request, event: str, props: dict | None = None, user=None) -> None:
        """Étape du parcours client vers PostHog (jamais l'administrateur, jamais bloquant)."""
        try:
            u = user if user is not None else getattr(request.state, "user", None)
            if u is not None and u["is_admin"]:
                return
            analytics.track(cfg, event, analytics.user_id(u["id"]) if u is not None else visitor(request), props)
        except Exception as exc:  # noqa: BLE001
            get_logger("web").debug("Mesure %s : %s", event, exc)

    @app.middleware("http")
    async def measure(request: Request, call_next):
        resp = await call_next(request)
        path0 = request.url.path
        if path0.startswith("/static/") and resp.status_code == 200 and "cache-control" not in resp.headers:
            # Images, polices, vidéos de démo : gardées une semaine par le navigateur (pages plus rapides) ;
            # CSS et JS : 1 h (changés à chaque mise à jour).
            heavy = path0.endswith((".png", ".jpg", ".jpeg", ".webp", ".svg", ".woff2", ".woff", ".mp4", ".ico"))
            resp.headers["Cache-Control"] = "public, max-age=604800" if heavy else "public, max-age=3600"
        try:
            path = request.url.path
            if (request.method == "GET" and resp.status_code == 200 and analytics.enabled(cfg)
                    and "text/html" in resp.headers.get("content-type", "")
                    and not path.startswith(analytics.SKIP_PREFIXES)):
                ua = request.headers.get("user-agent", "")
                u = getattr(request.state, "user", None)
                if not analytics.is_bot(ua) and not (u is not None and u["is_admin"]):
                    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").split(",")[0].strip()
                    analytics.pageview(cfg, analytics.user_id(u["id"]) if u is not None else visitor(request),
                                       f"https://{host}{path}", path, dict(request.query_params),
                                       request.headers.get("referer", ""), ua, client_ip(request), host)
        except Exception as exc:  # noqa: BLE001
            get_logger("web").debug("Mesure de la page : %s", exc)
        return resp

    def need_admin(request: Request):
        user = request.state.user
        if not user or not user["is_admin"]:
            raise HTTPException(403, "Réservé à l'administrateur de Clipper")
        return user

    def can_see(user, video) -> bool:
        if user is None or video is None:
            return False
        return video["user_id"] == user["id"] or (bool(user["is_admin"]) and video["user_id"] is None)

    def own_video(d: DB, request: Request, video_id: str):
        v = d.video(video_id)
        if not can_see(request.state.user, v):
            raise HTTPException(404, "Vidéo inconnue")
        return v

    def set_session(resp, user_id: int):
        resp.set_cookie(auth.COOKIE, auth.make_token(key, user_id), max_age=auth.DURATION, httponly=True,
                        samesite="lax", secure=cfg.server_mode)
        return resp

    def set_device(resp, token: str):
        resp.set_cookie(devices.COOKIE, token, max_age=devices.COOKIE_AGE, httponly=True,
                        samesite="lax", secure=cfg.server_mode)
        return resp

    def device_page(request: Request, d: DB, user, token: str, status_code: int = 200):
        """Mot de passe correct, mais le compte est lié à un autre appareil."""
        resp = templates.TemplateResponse(request, "login.html", {
            "mode": "device", "error": None, "devices": devices.active(d, user["id"]),
            "swaps_left": devices.swaps_left(cfg, d, user["id"]),
            "pending": devices.pending_token(key, user["id"]),
            "here": devices.label(request.headers.get("user-agent", ""))}, status_code=status_code)
        return set_device(resp, token)

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    async def form_data(request: Request) -> dict[str, str]:
        from urllib.parse import parse_qs
        return {k: v[0] for k, v in parse_qs((await request.body()).decode()).items()}

    @app.get("/login", response_class=HTMLResponse)
    def login_page(request: Request):
        return templates.TemplateResponse(request, "login.html", {
            "mode": "login", "error": {"1": "Adresse ou mot de passe incorrect.",
                                       "2": "Trop d'essais : réessayez dans 15 minutes.",
                                       "3": "Votre compte est maintenant utilisé sur un autre appareil. "
                                            "Reconnectez-vous pour l'utiliser ici."}.get(
                                           request.query_params.get("e", "")),
            "notice": "Mot de passe changé : connectez-vous avec le nouveau." if request.query_params.get("ok") == "mdp" else None,
            "mail_on": mailer.enabled()})

    failures: dict[str, list[float]] = {}  # essais ratés récents, par adresse IP et par e-mail

    def too_many(*keys: str) -> bool:
        cutoff = time.time() - LOGIN_WINDOW
        for k in keys:
            failures[k] = [t for t in failures.get(k, []) if t > cutoff]
        return any(len(failures[k]) >= LOGIN_MAX_FAILURES for k in keys)

    @app.post("/login")
    async def login(request: Request):
        form = await form_data(request)
        email = (form.get("email", "admin") or "admin").strip().lower()
        ip = request.headers.get("x-forwarded-for", request.client.host if request.client else "").split(",")[0].strip()
        keys = (f"ip:{ip}", f"mail:{email}")
        if too_many(*keys):
            return RedirectResponse("/login?e=2", status_code=303)
        d = DB(cfg.db_path)
        user = accounts.authenticate(d, email, form.get("password", ""))
        if not user:
            for k in keys:
                failures.setdefault(k, []).append(time.time())
            await asyncio.sleep(1.5)  # freine les essais en série
            return RedirectResponse("/login?e=1", status_code=303)
        failures.pop(f"mail:{email}", None)
        token = request.cookies.get(devices.COOKIE) or devices.new_token()
        if not devices.admit(cfg, d, user, token, request.headers.get("user-agent", "")):
            return device_page(request, d, user, token)
        resp = set_session(RedirectResponse("/", status_code=303), user["id"])
        return resp if user["is_admin"] else set_device(resp, token)

    # --- Mot de passe oublié : lien par e-mail (si Resend est branché), sinon l'assistant ---
    reset_asks: dict[str, list[float]] = {}  # demandes récentes, par adresse IP et par e-mail

    @app.get("/mot-de-passe-oublie", response_class=HTMLResponse)
    def forgot_page(request: Request):
        if not mailer.enabled():
            return RedirectResponse("/assistant?sujet=" + quote_plus("J'ai oublié mon mot de passe"), status_code=303)
        return templates.TemplateResponse(request, "login.html", {"mode": "forgot", "error": None, "sent": False})

    @app.post("/mot-de-passe-oublie", response_class=HTMLResponse)
    async def forgot(request: Request):
        form = await form_data(request)
        email = (form.get("email", "") or "").strip().lower()
        ip = request.headers.get("x-forwarded-for", request.client.host if request.client else "").split(",")[0].strip()
        cutoff = time.time() - 3600
        limited = False
        for k in (f"ip:{ip}", f"mail:{email}"):
            reset_asks[k] = [t for t in reset_asks.get(k, []) if t > cutoff]
            limited = limited or len(reset_asks[k]) >= 3
        if not limited and email:
            for k in (f"ip:{ip}", f"mail:{email}"):
                reset_asks[k].append(time.time())
            d = DB(cfg.db_path)
            user = d.user_by_email(email)
            if user is not None and not user["is_admin"]:
                link = f"{public_base(request)}/reinitialiser?t={mailer.reset_token(key, user)}"
                mailer.password_reset(cfg, user, link)
        # Même réponse que le compte existe ou non (on ne révèle pas qui est client).
        return templates.TemplateResponse(request, "login.html", {"mode": "forgot", "error": None, "sent": True, "email": email})

    @app.get("/reinitialiser", response_class=HTMLResponse)
    def reset_page(request: Request):
        token = request.query_params.get("t", "")
        ok = mailer.check_reset_token(key, DB(cfg.db_path), token) is not None
        return templates.TemplateResponse(request, "login.html", {
            "mode": "reset", "token": token,
            "error": None if ok else "Ce lien n'est plus valable (plus d'une heure, ou déjà utilisé). Demandez-en un nouveau.",
            "expired": not ok})

    @app.post("/reinitialiser", response_class=HTMLResponse)
    async def reset(request: Request):
        form = await form_data(request)
        token = form.get("t", "")
        d = DB(cfg.db_path)
        user = mailer.check_reset_token(key, d, token)
        if user is None:
            return templates.TemplateResponse(request, "login.html", {
                "mode": "reset", "token": token, "expired": True,
                "error": "Ce lien n'est plus valable (plus d'une heure, ou déjà utilisé). Demandez-en un nouveau."}, status_code=400)
        pw = form.get("password", "")
        if len(pw) < 8:
            return templates.TemplateResponse(request, "login.html", {
                "mode": "reset", "token": token, "expired": False,
                "error": "Mot de passe trop court : 8 caractères minimum."}, status_code=400)
        d.update_user(user["id"], pw_hash=accounts.hash_password(pw))
        get_logger("web").info("Compte %s : mot de passe changé par le lien e-mail", user["email"])
        return RedirectResponse("/login?ok=mdp", status_code=303)

    @app.post("/appareil")
    async def device_swap(request: Request):
        """« Utiliser Clipper sur cet appareil » : l'ancien appareil est déconnecté."""
        form = await form_data(request)
        uid = devices.check_pending(key, form.get("pending", ""))
        token = request.cookies.get(devices.COOKIE)
        d = DB(cfg.db_path)
        user = d.user(uid) if uid else None
        if user is None or not token:
            return RedirectResponse("/login", status_code=303)
        try:
            devices.swap(cfg, d, user, token, request.headers.get("user-agent", ""))
        except ValueError:
            return device_page(request, d, user, token, status_code=409)
        get_logger("web").info("Compte %s : passage sur un nouvel appareil", user["email"])
        return set_device(set_session(RedirectResponse("/", status_code=303), user["id"]), token)

    @app.get("/inscription", response_class=HTMLResponse)
    def signup_page(request: Request):
        return templates.TemplateResponse(request, "login.html", {
            "mode": "signup", "plan": request.query_params.get("offre", ""), "error": None,
            "amb_signup": request.query_params.get("ambassadeur") == "1",
            "interval": request.query_params.get("periode", "month")})

    @app.post("/inscription")
    async def signup(request: Request):
        form = await form_data(request)
        error = None
        if not form.get("cgv"):
            error = "Acceptez les conditions générales pour créer votre compte."
        else:
            try:
                uid = accounts.create_user(DB(cfg.db_path), form.get("email", ""), form.get("password", ""))
            except ValueError as exc:
                error = str(exc)
        if error:
            return templates.TemplateResponse(request, "login.html", {
                "mode": "signup", "error": error, "email": form.get("email", ""), "plan": form.get("plan", ""),
                "amb_signup": form.get("amb") == "1"},
                status_code=400)
        # Compte créé : on part tout de suite au paiement (une étape de moins pour le client).
        plans = accounts.plans(cfg)
        plan = form.get("plan") if form.get("plan") in plans else next(iter(plans), None)
        interval = "year" if form.get("interval") == "year" else "month"
        target = "/compte"
        if form.get("amb") == "1":
            target = "/ambassadeurs/espace"  # candidat ambassadeur : compte gratuit, pas de paiement
        elif plan and billing.enabled():
            try:
                d = DB(cfg.db_path)
                target = await run_in_threadpool(billing.checkout_url, cfg, d, d.user(uid), plan, interval,
                                                 public_base(request))
            except billing.BillingError as exc:
                get_logger("web").error("Paiement à l'inscription : %s", exc)
                if isinstance(exc, billing.StripeKeyError):
                    maintenance.stripe_key_alert(cfg, DB(cfg.db_path))
        token = request.cookies.get(devices.COOKIE) or devices.new_token()
        d = DB(cfg.db_path)
        if growth.attach_referrer(cfg, d, uid, request.cookies.get(growth.REF_COOKIE), request.cookies.get(devices.COOKIE)):
            await run_in_threadpool(growth.on_signup, cfg, d, uid)  # le parrain reçoit la validation
        growth.ref_code(d, d.user(uid))  # chaque compte a son propre lien de parrainage dès l'inscription
        devices.register(d, uid, token, request.headers.get("user-agent", ""))
        resp = set_device(set_session(RedirectResponse(target, status_code=303), uid), token)
        resp.delete_cookie(growth.REF_COOKIE)
        new_user = d.user(uid)
        analytics.identify(cfg, visitor(request), uid, {"inscrit_le": now()[:10]})
        track(request, "inscription", {"offre": plan or "", "periode": interval, "ambassadeur": form.get("amb") == "1",
                                       "parraine": bool(new_user["referred_by"]),
                                       "paiement_ouvert": target.startswith("http")}, user=new_user)
        return resp

    def confirm_and_announce(d: DB, user, session_id: str) -> bool:
        """Confirme le paiement ; si c'est un nouvel abonné, l'administrateur reçoit une notification."""
        was_active = accounts.is_active(user)
        ok = billing.confirm_checkout(d, user, session_id)
        fresh = d.user(user["id"])
        if ok and not was_active and accounts.is_active(fresh):
            try:
                growth.on_activated(cfg, d, fresh)  # date d'activation, mois offerts du parrainage
            except Exception as exc:  # noqa: BLE001
                get_logger("web").error("Parrainage à l'activation : %s", exc)
            try:
                analytics.track(cfg, "abonnement_active", analytics.user_id(fresh["id"]), {
                    "offre": fresh["plan"] or "", "fondateur": bool(fresh["founder"]),
                    "$set": {"offre": fresh["plan"] or "", "abonne": True}})
            except Exception:  # noqa: BLE001
                pass
            try:
                automation.new_subscriber(cfg, d, d.user(user["id"]))
            except Exception as exc:  # noqa: BLE001
                get_logger("web").warning("Notification « nouveau client » : %s", exc)
        return ok

    @app.post("/stripe/webhook")
    async def stripe_webhook(request: Request):
        """Webhook Stripe signé (facultatif) : activation, résiliation, impayé, remboursement tout de suite.
        Sans STRIPE_WEBHOOK_SECRET : 404, la synchronisation horaire suffit."""
        secret = os.environ.get("STRIPE_WEBHOOK_SECRET", "").strip()
        if not secret:
            raise HTTPException(404, "Webhook non configuré")
        payload = await request.body()
        try:
            event = webhook.verify(payload, request.headers.get("stripe-signature"), secret)
        except webhook.SignatureError as exc:
            get_logger("stripe").warning("Webhook Stripe refusé : %s", exc)
            return JSONResponse({"error": "signature"}, status_code=400)
        d = db()
        result = webhook.handle(
            d, event, on_checkout=lambda user, sid: confirm_and_announce(d, user, sid),
            notify_user=lambda uid, title, body: notify.notify(cfg, d, uid, title, body, "/compte"),
            alert_admin=lambda title, body: automation.admin_alert(cfg, d, f"stripe:{title}", title, body,
                                                                   "/resultats", every_hours=0))
        return {"ok": True, "result": result}

    @app.get("/bienvenue")
    def welcome(request: Request):
        """Retour de Stripe après paiement : abonnement activé, puis accueil prêt à recevoir la vidéo."""
        user = request.state.user
        if user and request.query_params.get("session") and not user["is_admin"]:
            try:
                confirm_and_announce(DB(cfg.db_path), user, request.query_params["session"])
            except billing.BillingError as exc:
                from urllib.parse import quote
                return RedirectResponse(f"/compte?erreur={quote(str(exc))}", status_code=303)
        return RedirectResponse("/?bienvenue=1", status_code=303)

    @app.get("/logout")
    def logout():
        resp = RedirectResponse("/", status_code=303)
        resp.delete_cookie(auth.COOKIE)
        return resp

    # --- Croissance : parrainage, ambassadeurs, vitrine --------------------------------
    @app.get("/r/{code}")
    def referral_link(request: Request, code: str):
        """Lien de parrainage : le code est gardé 60 jours, jusqu'à l'inscription."""
        resp = RedirectResponse("/?invitation=1#tarifs", status_code=303)
        if growth.referrer_by_code(db(), code):
            resp.set_cookie(growth.REF_COOKIE, code.strip().lower(), max_age=growth.REF_COOKIE_AGE, httponly=True,
                            samesite="lax", secure=cfg.server_mode)
        return resp

    @app.get("/exemples/{clip_id}.mp4")
    def example_clip(clip_id: int):
        """Clip mis en vitrine par l'administrateur (public, pour la page de vente)."""
        row = db().conn.execute("SELECT clip_path FROM clips WHERE id=? AND featured=1", (clip_id,)).fetchone()
        if not row or not row["clip_path"] or not Path(row["clip_path"]).exists():
            raise HTTPException(404, "Exemple introuvable")
        return FileResponse(row["clip_path"], media_type="video/mp4")

    @app.get("/export/{name}.csv")
    def export_csv(name: str, k: str = ""):
        """Tableaux lus par Google Sheets (=IMPORTDATA) : adresse secrète, jamais d'IBAN."""
        if name not in sheets.TABLES or not sheets.check(key, k):
            raise HTTPException(404, "Introuvable")
        return Response(sheets.csv_text(cfg, db(), name), media_type="text/csv; charset=utf-8",
                        headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"})

    @app.post("/api/clip/{clip_id}/featured")
    async def api_clip_featured(request: Request, clip_id: int):
        need_admin(request)
        body = await request.json()
        d = db()
        if not d.conn.execute("SELECT 1 FROM clips WHERE id=?", (clip_id,)).fetchone():
            raise HTTPException(404, "Clip inconnu")
        d.update_clip(clip_id, featured=int(bool(body.get("featured"))))
        return {"ok": True}

    @app.get("/ambassadeurs", response_class=HTMLResponse)
    def ambassadors_page(request: Request):
        r = ambassador.rules(cfg)
        return templates.TemplateResponse(request, "ambassadeurs.html", {
            "nav": "", "pct": int(r["pct"]), "months": r["months"], "rules": r,
            "duration": ambassador.duration_text(cfg),
            "logged": request.state.user is not None})

    @app.post("/api/admin/ambassador")
    async def api_admin_ambassador(request: Request):
        need_admin(request)
        body = await request.json()
        try:
            growth.set_ambassador(db(), str(body.get("email", "")), float(str(body.get("pct", 0)).replace(",", ".")))
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        return {"ok": True}

    @app.post("/api/admin/payout")
    async def api_admin_payout(request: Request):
        need_admin(request)
        body = await request.json()
        try:
            growth.record_payout(db(), int(body.get("user_id")), float(str(body.get("amount", 0)).replace(",", ".")))
        except (TypeError, ValueError) as exc:
            raise HTTPException(400, str(exc) or "Montant invalide")
        return {"ok": True}

    # --- Robot des ambassadeurs (ambassador.py) -------------------------------------------
    @app.get("/ambassadeurs/espace", response_class=HTMLResponse)
    def ambassador_space(request: Request):
        d = db()
        user = request.state.user
        if user["is_admin"]:
            return RedirectResponse("/resultats#ambassadeurs", status_code=303)
        app_row = ambassador.application(d, user["id"])
        amb = bool(user["affiliate_pct"])
        return templates.TemplateResponse(request, "ambassadeur_espace.html", {
            "nav": "compte", "user": user, "app": app_row, "amb": amb, "rules": ambassador.rules(cfg),
            "duration": ambassador.duration_text(cfg),
            "platforms": ambassador.PLATFORMS,
            "profile_url": ambassador.profile_url(app_row["platform"], app_row["handle"]) if app_row else "",
            "retry_days": ambassador.RETRY_DAYS,
            "retry_ok": bool(app_row) and app_row["status"] == "refusee" and ambassador.can_retry(app_row),
            "ref_link": f"{public_base(request)}/r/{growth.ref_code(d, user)}" if amb else "",
            "ref": growth.referral_stats(d, user) if amb else None,
            "bal": ambassador.balance(cfg, d, user["id"]) if amb else None,
            "iban": ambassador.mask_iban(ambassador.decrypt(cfg, user["payout_iban"])) if amb else "",
            "history": ambassador.withdrawals(d, user["id"]) if amb else [],
        })

    async def amb_call(request: Request, fn):
        user = request.state.user
        if user["is_admin"]:
            raise HTTPException(403, "L'administrateur ne peut pas être ambassadeur")
        body = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
        try:
            return await run_in_threadpool(fn, db(), user, body)
        except ambassador.AmbassadorError as exc:
            raise HTTPException(400, str(exc))

    @app.post("/api/ambassador/apply")
    async def api_ambassador_apply(request: Request):
        def go(d, user, body):
            row = ambassador.apply(cfg, d, user, str(body.get("platform", "")), str(body.get("profile", "")))
            track(request, "ambassadeur_candidature", {"plateforme": row["platform"]}, user=user)
            return {"ok": True, "code": row["code"]}
        return await amb_call(request, go)

    @app.post("/api/ambassador/check")
    async def api_ambassador_check(request: Request):
        def go(d, user, body):
            r = ambassador.check(cfg, d, user)
            track(request, "ambassadeur_verification", {"resultat": r.get("status", "")}, user=user)
            return {"ok": True, **r}
        return await amb_call(request, go)

    @app.post("/api/ambassador/payout")
    async def api_ambassador_payout(request: Request):
        def go(d, user, body):
            masked = ambassador.set_payout(cfg, d, user, str(body.get("name", "")), str(body.get("iban", "")),
                                           str(body.get("password", "")))
            return {"ok": True, "iban": masked}
        return await amb_call(request, go)

    @app.post("/api/ambassador/withdraw")
    async def api_ambassador_withdraw(request: Request):
        def go(d, user, body):
            amount = ambassador.request_withdrawal(cfg, d, user)
            track(request, "retrait_demande", user=user)
            return {"ok": True, "amount": amount}
        return await amb_call(request, go)

    @app.post("/api/admin/ambassador/app/{app_id}")
    async def api_admin_ambassador_app(request: Request, app_id: int):
        need_admin(request)
        body = await request.json()
        d = db()
        row = d.conn.execute("SELECT * FROM ambassador_apps WHERE id=?", (app_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "Candidature inconnue")
        if body.get("decision") == "accept":
            ambassador.accept(cfg, d, app_id)
        else:
            reason = str(body.get("reason", "")).strip() or "Profil ne correspondant pas au programme"
            ambassador.refuse(cfg, d, app_id, reason[:200])
        return {"ok": True}

    @app.post("/api/admin/withdrawal/{wid}")
    async def api_admin_withdrawal(request: Request, wid: int):
        need_admin(request)
        body = await request.json()
        try:
            ambassador.settle(cfg, db(), wid, bool(body.get("ok")), str(body.get("reason", "")).strip())
        except ambassador.AmbassadorError as exc:
            raise HTTPException(400, str(exc))
        return {"ok": True}

    @app.post("/api/admin/payout-account/{uid}")
    async def api_admin_payout_account(request: Request, uid: int):
        need_admin(request)
        body = await request.json()
        try:
            ambassador.validate_payout_account(cfg, db(), uid, bool(body.get("ok")), str(body.get("reason", "")).strip())
        except ambassador.AmbassadorError as exc:
            raise HTTPException(400, str(exc))
        return {"ok": True}

    @app.post("/api/settings/ambassadors")
    async def api_settings_ambassadors(request: Request):
        need_admin(request)
        body = await request.json()
        limits = {"ambassador_pct": (0, 60), "ambassador_min_followers": (0, 10_000_000),
                  "ambassador_min_videos": (0, 10_000), "payout_min_eur": (0, 1000), "ambassador_months": (0, 120)}
        for name, (lo, hi) in limits.items():
            if name in body:
                try:
                    value = float(str(body[name]).replace(",", ".").replace(" ", ""))
                except ValueError:
                    raise HTTPException(400, "Nombre invalide")
                if not lo <= value <= hi:
                    raise HTTPException(400, "Valeur hors limites")
                cfg.save_override(f"growth.{name}", value if name in ("ambassador_pct", "payout_min_eur") else int(value))
        if "ambassador_auto" in body:
            cfg.save_override("growth.ambassador_auto", bool(body["ambassador_auto"]))
        return {"ok": True}

    # --- Concours de la semaine ---------------------------------------------------------
    def contest_ctx(request: Request) -> dict:
        d = db()
        user = request.state.user
        admin = bool(user and user["is_admin"])
        week, _, end = contest.week_of()
        open_ = contest.enabled(cfg)
        ctx = {"nav": "", "open": open_, "admin": admin, "prizes": contest.prizes(cfg), "kinds": contest.KINDS,
               "week_label": contest.week_label(week), "ends_at": end.isoformat(),
               "min_views": contest.min_views(cfg), "max_entries": int(cfg.get("contest.max_entries", 5)),
               "entry_weeks": int(cfg.get("contest.entry_weeks", 4)),
               "ranking": contest.ranking(d, week, include_admin=admin and not open_) if (open_ or admin) else [],
               "winners": contest.winners(cfg, d), "part": None}
        if user is not None and (open_ or admin):
            taken = {r[0] for r in d.conn.execute(
                "SELECT clip_id FROM contest_entries WHERE user_id=? AND status='ok'", (user["id"],))}
            owner = "v.user_id IS NULL" if admin else "v.user_id = ?"
            clips = d.conn.execute(
                "SELECT c.id, c.title, c.topic, c.start, c.end FROM clips c JOIN videos v ON v.id = c.video_id"
                f" WHERE {owner} AND c.status NOT IN ('hors_duree', 'rejete') AND c.clip_path IS NOT NULL"
                " ORDER BY c.id DESC LIMIT 60", () if admin else (user["id"],)).fetchall()
            ctx["part"] = {
                "active": accounts.is_active(user), "alias": user["contest_alias"] or "",
                "ref_link": f"{public_base(request)}/r/{growth.ref_code(d, user)}",
                "entries": contest.my_entries(d, user["id"]),
                "clips": [{"id": c["id"], "title": c["title"] or c["topic"],
                           "length": int(round(c["end"] - c["start"]))} for c in clips if c["id"] not in taken],
            }
        if admin:
            ctx["reader_ready"] = contest.reader_ready(cfg)
            ctx["weeks"] = [{"week": w, "label": contest.week_label(w), "rows": contest.podium(cfg, d, w)}
                            for w in contest.weeks_closed(d, 4)]
        return ctx

    @app.get("/concours", response_class=HTMLResponse)
    def contest_page(request: Request):
        return templates.TemplateResponse(request, "concours.html", contest_ctx(request))

    @app.get("/concours/reglement", response_class=HTMLResponse)
    def contest_rules(request: Request):
        return templates.TemplateResponse(request, "concours_reglement.html", {
            "nav": "", "prizes": contest.prizes(cfg), "kinds": contest.KINDS, "min_views": contest.min_views(cfg),
            "max_entries": int(cfg.get("contest.max_entries", 5)), "entry_weeks": int(cfg.get("contest.entry_weeks", 4)),
            "tolerance": int(cfg.get("contest.duration_tolerance_s", 3)), "legal": cfg.get("legal", {}) or {}})

    @app.post("/api/contest/enter")
    async def api_contest_enter(request: Request):
        user = request.state.user
        body = await request.json()
        d = db()
        try:
            clip = get_clip(d, int(body.get("clip_id")), request)
        except (TypeError, ValueError):
            raise HTTPException(400, "Choisissez un clip")
        try:
            contest.enter(cfg, d, user, clip, str(body.get("url", "")), str(body.get("alias", "")))
        except contest.ContestError as exc:
            raise HTTPException(400, str(exc))
        except ConfigError:
            raise HTTPException(503, "Les inscriptions au concours sont momentanément fermées : réessayez plus tard")
        return {"ok": True}

    @app.post("/api/contest/withdraw/{entry_id}")
    def api_contest_withdraw(request: Request, entry_id: int):
        try:
            contest.withdraw(db(), request.state.user["id"], entry_id)
        except contest.ContestError as exc:
            raise HTTPException(404, str(exc))
        return {"ok": True}

    @app.post("/api/admin/contest/settings")
    async def api_admin_contest_settings(request: Request):
        need_admin(request)
        try:
            contest.save_settings(cfg, await request.json())
        except contest.ContestError as exc:
            raise HTTPException(400, str(exc))
        return {"ok": True, "enabled": contest.enabled(cfg)}

    @app.post("/api/admin/contest/decision")
    async def api_admin_contest_decision(request: Request):
        need_admin(request)
        body = await request.json()
        week, action = str(body.get("week", "")), body.get("action")
        try:
            pos = int(body.get("pos"))
            if action == "valider":
                return contest.validate(cfg, db(), week, pos)
            if action == "disqualifier":
                contest.disqualify(cfg, db(), week, pos, str(body.get("reason", "")))
            elif action == "envoye":
                contest.mark_sent(cfg, db(), week, pos)
            else:
                raise HTTPException(400, "Action inconnue")
        except (TypeError, ValueError) as exc:
            raise HTTPException(400, str(exc) or "Demande invalide")
        except billing.BillingError as exc:
            raise HTTPException(502, f"Stripe a refusé le crédit : {exc}")
        return {"ok": True}

    @app.post("/api/admin/contest/refresh")
    def api_admin_contest_refresh(request: Request):
        need_admin(request)
        try:
            n = contest.refresh(cfg, db())
        except (contest.ContestError, ConfigError) as exc:
            raise HTTPException(400, str(exc))
        return {"ok": True, "count": n}

    @app.get("/robots.txt", response_class=PlainTextResponse)
    def robots(request: Request):
        return (f"User-agent: *\nAllow: /\nDisallow: /api/\nDisallow: /export/\nDisallow: /settings\nDisallow: /messages\n"
                f"Sitemap: {public_base(request)}/sitemap.xml\n")

    @app.get("/sitemap.xml")
    def sitemap(request: Request):
        base = public_base(request)
        urls = "".join(f"<url><loc>{base}{p}</loc></url>" for p in
                       ("/", "/pro", "/ambassadeurs", "/concours", "/concours/reglement", "/telecharger", "/cgv", "/confidentialite", "/aide/recuperer-video"))
        return Response('<?xml version="1.0" encoding="UTF-8"?>'
                        f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>',
                        media_type="application/xml")

    @app.get("/pro", response_class=HTMLResponse)
    def pro_page(request: Request):
        """Lien d'accès pour les professionnels : offre Pro (chaîne YouTube connectée)."""
        pro = next(((k, p) for k, p in plans_shown.items() if p.get("youtube")), (None, None))
        return templates.TemplateResponse(request, "pro.html", {"nav": "", "pro_key": pro[0], "pro": pro[1]})

    @app.get("/telecharger", response_class=HTMLResponse)
    def install_page(request: Request):
        return templates.TemplateResponse(request, "telecharger.html", {"nav": "telecharger"})

    @app.get("/sw.js")
    def service_worker():
        # Servi à la racine pour couvrir tout le site (condition pour installer l'appli).
        return FileResponse(HERE / "static" / "sw.js", media_type="text/javascript",
                            headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"})

    @app.get("/cgv", response_class=HTMLResponse)
    def cgv(request: Request):
        return templates.TemplateResponse(request, "cgv.html", {"nav": "", "legal": cfg.get("legal", {}) or {}})

    @app.get("/mentions-legales", response_class=HTMLResponse)
    def legal_notice(request: Request):
        return templates.TemplateResponse(request, "mentions_legales.html", {"nav": "", "legal": cfg.get("legal", {}) or {}})

    @app.get("/confidentialite", response_class=HTMLResponse)
    def privacy(request: Request):
        return templates.TemplateResponse(request, "confidentialite.html",
                                          {"nav": "", "legal": cfg.get("legal", {}) or {}})

    if cfg.server_mode:
        # Un live coupé par un redémarrage du serveur est terminé avec ce qui a été enregistré.
        def recover_lives() -> None:
            time.sleep(5)  # laisse l'application finir de se monter
            try:
                d0 = DB(cfg.db_path)
                live.recover(cfg, d0)
                # Vidéos restées en attente (redémarrage pendant un traitement) : reprises tout de suite.
                waiting = [v for v in d0.videos() if v["status"] in pipeline.STEPS and not v["error"]]
                d0.conn.close()
                if waiting:
                    runner.submit("pipeline", "Traitement des vidéos", run_pipeline)
            except Exception as exc:  # noqa: BLE001
                get_logger("web").error("Reprise des lives : %s", exc)
            try:  # ménage du disque dès le démarrage (un disque plein bloque tous les téléchargements)
                freed = maintenance.cleanup(cfg, DB(cfg.db_path))
                get_logger("web").info("Ménage au démarrage : %.2f Go libérés, %.1f Go libres, occupé (Go) : %s",
                                       freed / 1e9, shutil.disk_usage(cfg.data_dir).free / 1e9,
                                       maintenance.breakdown(cfg))
            except Exception as exc:  # noqa: BLE001
                get_logger("web").error("Ménage au démarrage : %s", exc)
        threading.Thread(target=recover_lives, daemon=True, name="clipper-lives").start()

    if cfg.server_mode or cfg.get("scheduler.enabled", False):
        # Travaux automatiques : traitement, publication, statistiques, ménage.
        def schedule_loop() -> None:
            interval = float(cfg.get("scheduler.interval_minutes", 60)) * 60
            time.sleep(60)
            while True:
                runner.submit("tick", "Travaux automatiques", maintenance.tick)
                time.sleep(interval)
        threading.Thread(target=schedule_loop, daemon=True, name="clipper-planificateur").start()
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    tz = ZoneInfo(cfg.get("publish.timezone", "Europe/Paris"))

    def local_dt(iso: str | None) -> str:
        if not iso:
            return ""
        return datetime.fromisoformat(iso).astimezone(tz).strftime("%d/%m/%Y %H:%M")

    def fmt_credits(n) -> str:
        return f"{int(n):,}".replace(",", "\u202f")  # 15 000 (espace fine insécable)

    templates.env.filters.update(ts=fmt_ts, dur=fmt_duration, local_dt=local_dt, credits=fmt_credits, num=fmt_credits,
                            money=lambda x: f"{float(x or 0):.2f}".replace('.', ','))
    plans_shown = {k: {**p, "credits": accounts.plan_credits(cfg, p)} for k, p in accounts.plans(cfg).items()}
    templates.env.globals.update(PROGRESS_STEPS=PROGRESS_STEPS)
    templates.env.globals.update(STATUS_LABELS=STATUS_LABELS, CLIP_LABELS=CLIP_LABELS,
                                 PLANS=plans_shown, FORMATS=cfg.get("formats", {}) or {},
                                 CREDIT_GRID=accounts.credit_grid(cfg), SITE_URL=notify.site_url())

    def founder_offer() -> dict:
        """Offre fondateur affichée sur les tarifs (places restantes lues en base à chaque page)."""
        d = DB(cfg.db_path)
        return {"percent": int(growth.founder_percent(cfg)), "left": growth.founder_seats_left(cfg, d),
                "seats": int(cfg.get("growth.founder_seats", 0) or 0)}

    def contest_info() -> dict:
        lots = contest.prizes(cfg)
        return {"open": contest.enabled(cfg), "top": lots[0]["label"] if lots else ""}

    def invited_by_link(request: Request) -> bool:
        """Visiteur arrivé par un lien de parrainage (cookie encore valable) : 2ᵉ mois offert affiché."""
        try:
            return bool(growth.referrer_by_code(DB(cfg.db_path), request.cookies.get(growth.REF_COOKIE)))
        except Exception:  # noqa: BLE001
            return False

    def price_range() -> dict:
        prices = [float(p.get("monthly", 0)) for p in (accounts.plans(cfg) or {}).values() if p.get("monthly")]
        return {"low": f"{min(prices):g}", "high": f"{max(prices):g}", "count": str(len(prices))} if prices else {}

    templates.env.globals.update(price_range=price_range, invited_by_link=invited_by_link, founder_offer=founder_offer, founder_price=lambda p: growth.founder_price(cfg, p),
                                 contest_info=contest_info, scene_url=lambda slot, v="": scenes.url(cfg, slot, v))

    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")
    for sub in ("clips", "thumbs", "frames"):
        app.mount(f"/media/{sub}", StaticFiles(directory=str(cfg.subdir(sub))), name=sub)

    def db() -> DB:
        return DB(cfg.db_path)  # une connexion par requête : SQLite + threads

    def media(path: str | None, sub: str) -> str | None:
        if not path:
            return None
        p = Path(path)
        try:
            rel = p.relative_to(cfg.subdir(sub))
        except ValueError:
            return None
        stamp = int(p.stat().st_mtime) if p.exists() else 0
        return f"/media/{sub}/{rel.as_posix()}?v={stamp}"

    def clip_dict(c) -> dict:
        frames = json.loads(c["frames_json"] or "{}").get("frames", [])
        return {
            "id": c["id"], "video_id": c["video_id"], "status": c["status"],
            "status_label": CLIP_LABELS.get(c["status"], c["status"]),
            "start": c["start"], "end": c["end"], "duration": c["end"] - c["start"],
            "start_label": fmt_ts(c["start"]), "end_label": fmt_ts(c["end"]),
            "duration_label": fmt_duration(c["end"] - c["start"]),
            "credits": accounts.clip_credits(cfg, c["end"] - c["start"]),
            "topic": c["topic"], "score": c["score"], "reason": c["reason"],
            "reject_reason": c["reject_reason"],
            "titles": json.loads(c["titles_json"] or "[]"), "title": c["title"] or "",
            "description": c["description"] or "", "tags": json.loads(c["tags_json"] or "[]"),
            "thumb_text": c["thumb_text"] or "",
            "clip_url": media(c["clip_path"], "clips") if c["clip_path"] and Path(c["clip_path"]).exists() else None,
            "clip_gone": bool(c["clip_path"]) and not Path(c["clip_path"]).exists(),
            "thumb_url": media(c["thumb_path"], "thumbs"),
            "frames": [{"url": media(f["path"], "frames"), "face": f["face"] > 0} for f in frames],
            "thumb_frame": c["thumb_frame"],
            "recut_pending": bool(c["clip_path"]) and c["cut_sig"] != cut.clip_signature(c),
            "busy": runner.busy_with(f"recut:{c['id']}"),
            "youtube_id": c["youtube_id"], "publish_at": local_dt(c["publish_at"]),
            "featured": bool(c["featured"]),
            "sub_pos": cut.text_settings(c)[0], "title_pos": cut.text_settings(c)[1],
            "overlay_title": c["overlay_title"] or "",
            "hook": cut.hook_text(c), "criteria": criteria_rows(c),
            "has_words": c["start_sentence"] is not None,
            "platforms": [{"key": k, "label": titles.PLATFORM_LABELS[k], **v}
                          for k, v in json.loads(c["platforms_json"] or "{}").items() if k in titles.PLATFORM_LABELS],
            "framing": c["framing"] or "auto",
            "frame_pos": next((k for k, v in framing.POSITIONS.items() if c["frame_x"] is not None
                               and abs(v - c["frame_x"]) < 0.01), "auto"),
            "layout_label": framing.LAYOUT_LABELS.get(c["layout"] or "", "Image entière" if c["layout"] == "plein" else ""),
        }

    # --- Pages --------------------------------------------------------------------
    def usage(d: DB, user) -> dict:
        used = accounts.used_seconds(d, user["id"])
        limit = accounts.limit_seconds(cfg, user)
        cused, climit = accounts.used_credits(cfg, d, user["id"]), accounts.limit_credits(cfg, user)
        finite = climit != float("inf")
        return {"credits_used": cused, "credits_limit": climit if finite else None,
                "credits_left": max(0, climit - cused) if finite else None,
                "credits_pct": min(100, round(100 * cused / climit)) if finite and climit else 0,
                "used_h": used / 3600, "limit_h": limit / 3600 if limit != float("inf") else None,
                "pct": min(100, round(100 * used / limit)) if limit and limit != float("inf") else 0,
                "active": accounts.is_active(user)}

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        user = request.state.user
        if user is None:
            d = db()
            referrer = growth.referrer_by_code(d, request.cookies.get(growth.REF_COOKIE))
            return templates.TemplateResponse(request, "landing.html", {
                "nav": "", "links_ok": watch.links_ok(cfg), "deleted": request.query_params.get("compte") == "supprime",
                "invited": referrer is not None and bool(cfg.get("growth.referral", True) or referrer["affiliate_pct"]),
                "examples": growth.featured_clips(d), "reviews": reviews.published(d),
                "review_stats": reviews.summary(d)})
        d = db()
        costs = d.cost_by_video()
        videos = []
        for v in d.user_videos(user["id"], bool(user["is_admin"])):
            clips = d.clips(v["id"])
            videos.append({
                "id": v["id"], "title": v["title"] or v["url"], "status": v["status"],
                "error": v["error"], "paused": v["paused"], "note": v["note"], "duration": v["duration"] or 0, "cost": costs.get(v["id"], 0),
                "cancelled": bool(v["cancelled"]), "timings": timings_text(v["timings"]),
                "can_cancel": v["status"] in pipeline.STEPS and not v["cancelled"] and not v["error"],
                "n_candidates": sum(c["status"] == "candidat" for c in clips),
                "n_valid": sum(c["status"] in ("valide", "upload_en_cours", "programme") for c in clips),
                "n_total": sum(c["status"] != "hors_duree" for c in clips),
                "progress": video_progress(v["status"]),
                "thumb": poster_url(v, clips),
                "step": video_step(v["status"]),
            })
        queue = [clip_dict(c) for c in publish.queue(d)]
        scheduled = [clip_dict(c) for c in sorted(publish.clips_of(d, ["programme", "upload_en_cours"]),
                                                  key=lambda c: c["publish_at"] or "", reverse=True)[:30]]
        return templates.TemplateResponse(request, "index.html", {
            "videos": videos, "queue": queue, "scheduled": scheduled,
            "total_cost": d.total_cost(), "quota_left": quota.remaining(cfg, d),
            "quota_max": quota.daily_limit(cfg), "uploads_left": quota.uploads_left(cfg, d),
            "quota_per_clip": quota.cost_per_clip(cfg),
            "stats": d.all_stats(), "nav": "home", "user": user, "usage": usage(d, user),
            "welcome": bool(request.query_params.get("bienvenue")),
            # Sur un serveur sans proxy ni cookies, YouTube bloque les liens : l'envoi de fichier passe en premier.
            "links_ok": watch.links_ok(cfg),
        })

    @app.get("/video/{video_id}", response_class=HTMLResponse)
    def video_page(request: Request, video_id: str):
        d = db()
        v = own_video(d, request, video_id)
        vcfg = cfg.for_format(v["format"])
        clips = [clip_dict(c) for c in d.clips(video_id)]
        main = [c for c in clips if c["status"] != "hors_duree"]
        rejected = [c for c in clips if c["status"] == "hors_duree"]
        if not request.state.user["is_admin"]:
            # Client : une galerie de clips prêts à publier, sans réglages.
            for c in main:
                tags = " ".join("#" + "".join(t.split()) for t in c["tags"][:5])
                c["caption"] = (c["title"] + ("\n\n" + tags if tags else "")).strip()
            me = request.state.user
            invite = (f"{public_base(request)}/r/{growth.ref_code(d, me)}"
                      if not me["is_admin"] and cfg.get("growth.referral", True) else "")
            return templates.TemplateResponse(request, "clips.html", {
                "invite_link": invite, "ask_review": reviews.should_ask(d, me),
                "nav": "home", "video": v, "clips": [c for c in main if c["status"] != "rejete" and c["clip_url"]],
                "expired": sum(1 for c in d.clips(video_id) if c["expired"] and c["status"] != "rejete"),
                "keep_hours": maintenance.clip_keep_hours(cfg, me),
                "vertical": v["format"] == "vertical", "yt": youtube_state(request.state.user)})
        return templates.TemplateResponse(request, "video.html", {
            "nav": "home", "video": v, "clips": main, "rejected": rejected, "cost": d.cost_by_video().get(video_id, 0),
            "user": request.state.user, "vertical": v["format"] == "vertical",
            "limits": {"min": vcfg.get("clips.min_duration_s", 120), "max": vcfg.get("clips.max_duration_s", 300),
                       "admin": bool(request.state.user["is_admin"])},
        })

    # --- API : traitement ----------------------------------------------------------
    def run_pipeline(c: Config, d: DB) -> None:
        """Une tâche par vidéo en attente : les ouvriers les traitent en parallèle (plusieurs clients
        servis en même temps), chacune n'est prise qu'une fois (clé `pipeline:<id>` + `pipeline.claim`)."""
        max_attempts = int(c.get("run.max_attempts", 3))
        for v in d.videos(list(pipeline.STEPS)):
            if v["attempts"] < max_attempts:
                runner.submit(f"pipeline:{v['id']}", "Création des clips",
                              lambda c2, d2, vid=v["id"]: pipeline.run(c2, d2, only=vid))

    def clips_after_live(video_id: str) -> None:
        """Fin d'un live : travail propre à cette vidéo, pour qu'elle ne soit jamais écartée parce qu'un
        autre traitement est déjà en cours (la clé « pipeline » serait refusée en doublon)."""
        runner.submit(f"pipeline:{video_id}", "Création des clips du live",
                      lambda c, d: pipeline.run(c, d, only=video_id))

    CLIENT_FORMATS = ("paysage", "vertical")  # clips courts ; le 16:9 long (2 à 5 min) reste réservé à l'admin

    def pick_format(value, user=None) -> str:
        """Format des clips : 16:9 paysage par défaut, 9:16 vertical au choix."""
        allowed = CLIENT_FORMATS if user is not None and not user["is_admin"] else tuple(cfg.get("formats") or {})
        return value if value in allowed else "paysage"

    def need_active(user) -> None:
        if not accounts.is_active(user):
            raise HTTPException(402, "Choisissez un abonnement (page Compte) pour créer des clips")

    @app.post("/api/add")
    async def api_add(request: Request):
        body = await request.json()
        url = str(body.get("url", "")).strip()
        user = request.state.user
        fmt = pick_format(body.get("format"), user)
        if not url.startswith("http"):
            raise HTTPException(400, "Collez un lien complet (https://…) : YouTube, TikTok, Instagram, Drive…")
        need_active(user)
        if not user["is_admin"] and not body.get("rights"):
            raise HTTPException(400, "Cochez la case pour confirmer que la vidéo est à vous (ou que son auteur vous a autorisé)")
        def link_failed(message: str) -> JSONResponse:
            # « import » : la page affiche « Importer la vidéo » et la marche à suivre pour récupérer le fichier.
            return JSONResponse({"error": message, "import": True}, status_code=400)

        if not ingest.is_share_link(url) and not watch.links_ok(cfg):
            return link_failed("La lecture des liens YouTube, TikTok… ouvre très bientôt. "
                               "En attendant, importez le fichier de la vidéo.")
        if "spotify.com" in url:
            raise HTTPException(400, "Spotify n'est pas pris en charge : ses contenus sont protégés.")
        if live.is_live_url(url):
            # Live TikTok : enregistré jusqu'à la fin du direct (ou « Arrêter »), puis clips comme d'habitude.
            try:
                vid = await run_in_threadpool(
                    live.start, cfg, db(), url, user, fmt,
                    clips_after_live)
            except (ValueError, PermissionError) as exc:
                raise HTTPException(400, str(exc))
            track(request, "video_importee", {"source": "live", "format": fmt})
            return {"ok": True, "added": 1, "live": vid}
        if ingest.is_share_link(url):
            try:
                ingest.direct_link(url)
            except ValueError as exc:
                raise HTTPException(400, str(exc))

            def job(c: Config, d: DB) -> None:
                ingest.import_link(c, d, url, user=d.user(user["id"]), fmt=fmt)
                run_pipeline(c, d)
            runner.submit(f"lien:{url}", "Import de la vidéo", job)
            track(request, "video_importee", {"source": "drive_dropbox", "format": fmt})
            return {"ok": True, "added": 1}
        try:
            # Lecture du lien tout de suite : le client voit l'erreur (lien privé, forfait…) dans la page.
            added, dupes, short = await run_in_threadpool(ingest.add_url, cfg, db(), url, user, fmt)
        except PermissionError as exc:
            raise HTTPException(400, str(exc))
        except ValueError as exc:
            return link_failed(str(exc))
        except Exception as exc:  # noqa: BLE001
            get_logger("web").warning("Lien illisible (%s) : %s", url, exc)
            if user["is_admin"]:
                return link_failed(f"Lien illisible : {exc}")
            return link_failed("Clipper n'arrive pas à lire ce lien pour le moment.")
        get_logger("web").info("%d vidéo(s) ajoutée(s), %d déjà connue(s), %d trop courte(s)", added, dupes, short)
        if not added:
            raise HTTPException(400, "Cette vidéo est déjà dans votre liste" if dupes else "Vidéo trop courte pour en tirer des clips")
        runner.submit("pipeline", "Traitement des vidéos", run_pipeline)
        track(request, "video_importee", {"source": "lien", "format": fmt})
        return {"ok": True, "added": added}

    @app.post("/api/video/{video_id}/live/stop")
    def api_live_stop(request: Request, video_id: str):
        d = db()
        v = own_video(d, request, video_id)
        if v["status"] != live.STATUS:
            raise HTTPException(409, "Ce live n'est plus en cours d'enregistrement")
        if not live.stop(video_id):
            raise HTTPException(409, "L'enregistrement est déjà terminé : les clips arrivent")
        return {"ok": True}

    @app.post("/api/run")
    def api_run():
        runner.submit("pipeline", "Traitement des vidéos", run_pipeline)
        return {"ok": True}

    @app.post("/api/video/{video_id}/retry")
    def api_retry(request: Request, video_id: str):
        d = db()
        own_video(d, request, video_id)
        d.update_video(video_id, attempts=0, error=None, note=None)
        runner.submit("pipeline", "Traitement des vidéos", run_pipeline)
        return {"ok": True}

    @app.post("/api/video/{video_id}/cancel")
    def api_video_cancel(request: Request, video_id: str):
        """« Annuler » : la vidéo s'arrête après l'étape en cours (rien n'est perdu, « Reprendre » la relance).
        Une vidéo annulée n'est décomptée ni des heures ni des crédits."""
        d = db()
        v = own_video(d, request, video_id)
        if v["status"] not in pipeline.STEPS:
            raise HTTPException(409, "Cette vidéo ne peut plus être annulée : ses clips sont prêts")
        d.update_video(video_id, cancelled=1)
        get_logger("web").info("[%s] Annulation demandée", video_id)
        return {"ok": True}

    @app.post("/api/video/{video_id}/resume")
    def api_video_resume(request: Request, video_id: str):
        d = db()
        v = own_video(d, request, video_id)
        if not v["cancelled"]:
            return {"ok": True}
        user = request.state.user
        if not user["is_admin"]:
            d.update_video(video_id, cancelled=0)  # compté de nouveau : la place doit suffire
            try:
                accounts.check_room(cfg, d, user, 0)
            except (ValueError, PermissionError) as exc:
                d.update_video(video_id, cancelled=1)
                raise HTTPException(402, str(exc))
        d.update_video(video_id, cancelled=0, attempts=0, error=None)
        runner.submit(f"pipeline:{video_id}", "Traitement des vidéos",
                      lambda cf, dd: pipeline.run(cf, dd, only=video_id))
        return {"ok": True}

    @app.post("/api/video/{video_id}/search")
    async def api_video_search(request: Request, video_id: str):
        """Recherche libre d'un moment (« quand il parle d'argent ») dans une vidéo déjà traitée : les
        passages trouvés deviennent de nouveaux clips (titres, découpe, miniatures en tâche de fond)."""
        d = db()
        v = own_video(d, request, video_id)
        body = await request.json()
        query = " ".join(str(body.get("query") or "").split())[:160]
        if len(query) < 3:
            raise HTTPException(400, "Décrivez le moment à chercher en quelques mots")
        if v["status"] != "en_revue":
            raise HTTPException(409, "Attendez que les premiers clips soient prêts pour chercher un moment précis")
        if (json.loads(v["meta_json"] or "{}") or {}).get("mode") == "temps_forts":
            raise HTTPException(409, "Cette vidéo n'a presque pas de paroles : la recherche par sujet n'est pas possible")
        if not (v["file_path"] and Path(v["file_path"]).exists()) and not pipeline.can_refetch(v):
            raise HTTPException(409, "La vidéo d'origine a été effacée de nos serveurs pour faire de la place : "
                                     "réimportez-la pour y chercher un moment")
        user = request.state.user
        try:
            accounts.check_room(cfg, d, user, 0)
        except (ValueError, PermissionError) as exc:
            raise HTTPException(402, str(exc))
        if runner.busy_with(f"pipeline:{video_id}"):
            raise HTTPException(409, "Une recherche est déjà en cours sur cette vidéo : patientez quelques minutes")

        def job(cf: Config, dd: DB) -> None:
            vcfg = cf.for_format(dd.video(video_id)["format"])
            added = selection.search_moments(vcfg, dd, video_id, query)
            if not added:
                dd.update_video(video_id, status="en_revue")  # rien trouvé : la vidéo reste telle quelle
                try:
                    notify.notify(cf, dd, dd.video(video_id)["user_id"], "🔎 Aucun moment trouvé",
                                     f"Rien ne correspond à « {query} » dans cette vidéo.", f"/video/{video_id}")
                except Exception:  # noqa: BLE001
                    pass
                return
            if pipeline.claim(video_id):
                try:
                    pipeline.process_video(cf, dd, video_id)
                finally:
                    pipeline.release(video_id)
        runner.submit(f"pipeline:{video_id}", "Recherche d'un moment", job)
        track(request, "recherche_moment", {})
        return {"ok": True}

    @app.post("/api/video/{video_id}/delete")
    def api_video_delete(request: Request, video_id: str):
        d = db()
        v = own_video(d, request, video_id)
        # Seulement une vidéo terminée sans clip (ou en échec, ou annulée) : les clips livrés restent décomptés.
        clips = d.clips(video_id)
        if v["cancelled"] and v["status"] != "en_revue":
            if not pipeline.claim(video_id):  # pas pendant qu'un ouvrier termine son étape dessus
                raise HTTPException(409, "La vidéo termine son étape en cours : réessayez dans une minute")
            pipeline.release(video_id)
        elif not (v["status"] == "en_revue" or v["error"]) or any(c["status"] != "hors_duree" for c in clips):
            raise HTTPException(409, "Seule une vidéo sans clip peut être retirée")
        accounts.delete_video(cfg, d, video_id)
        return {"ok": True}

    @app.get("/api/state")
    def api_state(request: Request):
        d = db()
        user = request.state.user
        videos = d.user_videos(user["id"], bool(user["is_admin"]))
        statuses = {v["id"]: v["status"] for v in videos}
        if user["is_admin"]:
            return {**runner.state(), "videos": statuses, "quota_left": quota.remaining(cfg, d)}
        # Un client ne voit ni le journal ni les travaux des autres comptes.
        max_attempts = int(cfg.get("run.max_attempts", 3))
        working = [v for v in videos if v["status"] in pipeline.STEPS and v["attempts"] < max_attempts
                   and not v["error"] and not v["paused"] and not v["cancelled"]]
        return {"current": "Création de vos clips" if working else None, "pending": 0, "logs": [],
                "error": None, "videos": statuses}

    # --- API : clips ---------------------------------------------------------------
    def get_clip(d: DB, clip_id: int, request: Request):
        c = d.clip(clip_id)
        if not c or not can_see(request.state.user, d.video(c["video_id"])):
            raise HTTPException(404, "Clip inconnu")
        return c

    @app.get("/api/clip/{clip_id}")
    def api_clip(clip_id: int, request: Request):
        return clip_dict(get_clip(db(), clip_id, request))

    @app.get("/clip/{clip_id}/telecharger")
    def clip_download(clip_id: int, request: Request):
        """Téléchargement direct du clip (fichier .mp4 enregistré, pas ouvert dans le lecteur)."""
        d = db()
        c = get_clip(d, clip_id, request)
        p = Path(c["clip_path"]) if c["clip_path"] else None
        if not p or not p.exists():
            raise HTTPException(404, "Ce clip n'est plus disponible")
        v = d.video(c["video_id"])
        if v and v["format"] != "vertical":
            # Téléchargement toujours au format TikTok (9:16) : un clip 16:9 est mis en vertical sur fond flou.
            try:
                p = cut.tiktok_version(p)
            except RuntimeError as exc:
                logging.getLogger("clipper").error("Version TikTok du clip %s : %s", clip_id, exc)
        name = re.sub(r"[^\w\- ]+", "", (c["title"] or c["topic"] or "").strip(), flags=re.UNICODE)[:60].strip()
        return FileResponse(p, media_type="video/mp4", filename=f"{name or 'clip'} - Clipper.mp4")

    @app.post("/api/clip/{clip_id}/decision")
    async def api_decision(clip_id: int, request: Request):
        d = db()
        c = get_clip(d, clip_id, request)
        decision = (await request.json()).get("decision")
        if c["status"] in ("programme", "upload_en_cours"):
            raise HTTPException(409, "Ce clip est déjà envoyé sur YouTube")
        if decision == "valide":
            if c["cut_sig"] != cut.clip_signature(c):
                raise HTTPException(409, "Attendez la fin de la re-découpe avant de valider")
            if not (c["title"] or "").strip():
                raise HTTPException(400, "Le clip n'a pas de titre")
            d.update_clip(clip_id, status="valide", queued_at=now())
        elif decision in ("rejete", "candidat"):
            d.update_clip(clip_id, status=decision, queued_at=None)
            c = d.clip(clip_id)
            if decision == "candidat" and not (c["clip_path"] and Path(c["clip_path"]).exists()):
                # Clip repris après que le ménage a effacé son fichier : il est refait.
                try:
                    refetch = source_gone(d, c)
                except HTTPException:  # vidéo envoyée depuis l'appareil et déjà effacée : rien à refaire
                    return clip_dict(d.clip(clip_id))

                def job(cf: Config, dd: DB) -> None:
                    if refetch:
                        refetch_or_explain(cf, dd, c["video_id"])
                    cut.cut_one(cf, dd, clip_id)
                runner.submit(f"recut:{clip_id}", f"Clip {clip_id} refait", job)
        else:
            raise HTTPException(400, "Décision inconnue")
        return clip_dict(d.clip(clip_id))

    @app.post("/api/clip/{clip_id}/fields")
    async def api_fields(clip_id: int, request: Request):
        d = db()
        c = get_clip(d, clip_id, request)
        if c["status"] in ("programme", "upload_en_cours"):
            raise HTTPException(409, "Ce clip est déjà envoyé : modifiez-le dans YouTube Studio")
        body = await request.json()
        fields: dict = {}
        if "title" in body:
            title = " ".join(str(body["title"]).split())
            if len(title) > int(cfg.get("titles.max_chars", 60)):
                raise HTTPException(400, f"Titre trop long ({len(title)} caractères, {cfg.get('titles.max_chars', 60)} max)")
            fields["title"] = title
        if "description" in body:
            fields["description"] = str(body["description"]).strip()
        if "tags" in body:
            tags = body["tags"] if isinstance(body["tags"], list) else str(body["tags"]).split(",")
            fields["tags"] = [t.strip() for t in tags if t.strip()][:15]
        if "thumb_text" in body:
            fields["thumb_text"] = " ".join(str(body["thumb_text"]).split())
        if fields:
            d.update_clip(clip_id, **fields)
        if "thumb_text" in fields:
            thumbs.render_thumb(cfg, d, clip_id)
        return clip_dict(d.clip(clip_id))

    @app.post("/api/clip/{clip_id}/frame")
    async def api_frame(clip_id: int, request: Request):
        d = db()
        get_clip(d, clip_id, request)
        idx = int((await request.json()).get("index", 0))
        d.update_clip(clip_id, thumb_frame=idx)
        thumbs.render_thumb(cfg, d, clip_id)
        return clip_dict(d.clip(clip_id))

    def source_gone(d: DB, c) -> bool:
        """Vidéo d'origine effacée par le ménage du disque : vrai s'il faut la retélécharger avant de
        refaire le clip (13/12/2026 ; avant, le clip ne pouvait plus être modifié). Fichier envoyé
        depuis l'appareil : impossible à récupérer, on demande de le réimporter."""
        v = d.video(c["video_id"])
        if v["file_path"] and Path(v["file_path"]).exists():
            return False
        if not pipeline.can_refetch(v):
            raise HTTPException(409, "La vidéo d'origine a été effacée de nos serveurs pour faire de la place : "
                                     "réimportez-la pour modifier ce clip")
        return True

    def refetch_or_explain(cf: Config, dd: DB, video_id: str) -> None:
        try:
            pipeline.refetch_source(cf, dd, video_id)
        except Exception as exc:  # noqa: BLE001
            get_logger("web").error("[%s] Source non récupérée : %s", video_id, exc)
            raise RuntimeError("La vidéo d'origine n'a pas pu être récupérée (la plateforme refuse en ce moment) : "
                               "réessayez plus tard, ou réimportez la vidéo") from exc

    @app.post("/api/clip/{clip_id}/adjust")
    async def api_adjust(clip_id: int, request: Request):
        d = db()
        c = get_clip(d, clip_id, request)
        if c["status"] in ("programme", "upload_en_cours"):
            raise HTTPException(409, "Ce clip est déjà envoyé sur YouTube")
        refetch = source_gone(d, c)
        body = await request.json()
        which, delta = body.get("which"), float(body.get("delta", 0))
        start, end = c["start"], c["end"]
        if which == "start":
            start = max(0.0, start + delta)
        elif which == "end":
            end = min(d.video(c["video_id"])["duration"] or end + delta, end + delta)
        else:
            raise HTTPException(400, "Borne inconnue")
        vcfg = cfg.for_format(d.video(c["video_id"])["format"])
        min_s, max_s = vcfg.get("clips.min_duration_s", 120), vcfg.get("clips.max_duration_s", 300)
        if not (min_s <= end - start <= max_s):
            raise HTTPException(400, f"Durée hors limites ({fmt_duration(end - start)}) : "
                                     f"entre {fmt_duration(min_s)} et {fmt_duration(max_s)}")
        try:
            # Le clip ajusté n'est plus aligné sur les phrases : on ne le recale plus automatiquement.
            d.update_clip(clip_id, start=round(start, 3), end=round(end, 3),
                          status="candidat" if c["status"] == "valide" else c["status"], queued_at=None)
        except Exception as exc:  # noqa: BLE001 — collision improbable avec un autre clip
            raise HTTPException(409, f"Bornes impossibles : {exc}")

        def job(cf: Config, dd: DB) -> None:
            if refetch:
                refetch_or_explain(cf, dd, c["video_id"])
            cut.cut_one(cf, dd, clip_id)
            thumbs.render_thumb(cf, dd, clip_id)
        runner.submit(f"recut:{clip_id}", f"Re-découpe du clip {clip_id}", job)
        return clip_dict(d.clip(clip_id))

    @app.get("/api/clip/{clip_id}/words")
    def api_clip_words(clip_id: int, request: Request):
        """Mots autour du clip (20 s avant et après) pour régler début et fin en touchant un mot."""
        d = db()
        c = get_clip(d, clip_id, request)
        try:
            words = cut.clip_words(d, c)
        except RuntimeError:
            raise HTTPException(404, "Ce clip n'a pas de transcription")
        near = [w for w in words if c["start"] - 20 <= w.start <= c["end"] + 20][:900]
        return {"words": [{"t0": round(w.start, 3), "t1": round(w.end, 3), "text": w.text,
                           "inside": c["start"] <= w.start < c["end"]} for w in near],
                "start": c["start"], "end": c["end"], "word_fix": c["word_fix"] or ""}

    @app.post("/api/clip/{clip_id}/bounds")
    async def api_clip_bounds(clip_id: int, request: Request):
        """Écran de relecture : début et fin choisis en touchant un mot de la transcription, et mots du
        sous-titre corrigés pour ce clip. Re-découpe en tâche de fond, sans relancer l'IA."""
        d = db()
        c = get_clip(d, clip_id, request)
        if c["status"] in ("programme", "upload_en_cours"):
            raise HTTPException(409, "Ce clip est déjà envoyé sur YouTube")
        body = await request.json()
        start, end = c["start"], c["end"]
        try:
            words = cut.clip_words(d, c)
        except RuntimeError:
            words = []
        if "start_word" in body or "end_word" in body:
            if not words:
                raise HTTPException(409, "Ce clip n'a pas de transcription")
            by_t = {round(w.start, 3): (i, w) for i, w in enumerate(words)}
            try:
                if "start_word" in body:
                    i, w = by_t[round(float(body["start_word"]), 3)]
                    prev_end = words[i - 1].end if i else 0.0
                    start = max(prev_end, w.start - 0.15, 0.0)
                if "end_word" in body:
                    i, w = by_t[round(float(body["end_word"]), 3)]
                    next_start = words[i + 1].start if i + 1 < len(words) else w.end + 0.3
                    end = min(next_start, w.end + 0.3)
            except (KeyError, TypeError, ValueError):
                raise HTTPException(400, "Mot introuvable")
        if end <= start:
            raise HTTPException(400, "La fin doit venir après le début")
        vcfg = cfg.for_format(d.video(c["video_id"])["format"])
        min_s, max_s = vcfg.get("clips.min_duration_s", 120), vcfg.get("clips.max_duration_s", 300)
        if not (min_s - bounds.TOLERANCE_S <= end - start <= max_s + bounds.TOLERANCE_S):
            raise HTTPException(400, f"Durée hors limites ({fmt_duration(end - start)}) : "
                                     f"entre {fmt_duration(min_s)} et {fmt_duration(max_s)}")
        fix = c["word_fix"] or ""
        if "word_fix" in body:
            fix = captions.dictionary_text(captions.parse_dictionary(str(body["word_fix"])[:4000]))
        if runner.busy_with(f"recut:{clip_id}"):
            raise HTTPException(409, "Le clip est déjà en cours de modification : patientez quelques secondes")
        refetch = source_gone(d, c)
        try:
            d.update_clip(clip_id, start=round(start, 3), end=round(end, 3), word_fix=fix or None,
                          status="candidat" if c["status"] == "valide" else c["status"], queued_at=None)
        except Exception as exc:  # noqa: BLE001 — collision improbable avec un autre clip
            raise HTTPException(409, f"Bornes impossibles : {exc}")
        c = d.clip(clip_id)
        if c["clip_path"] and Path(c["clip_path"]).exists() and c["cut_sig"] == cut.clip_signature(c):
            return clip_dict(c)

        def job(cf: Config, dd: DB) -> None:
            if refetch:
                refetch_or_explain(cf, dd, c["video_id"])
            cut.cut_one(cf, dd, clip_id)
            thumbs.render_thumb(cf, dd, clip_id)
        runner.submit(f"recut:{clip_id}", f"Re-découpe du clip {clip_id}", job)
        return clip_dict(d.clip(clip_id))

    @app.get("/video/{video_id}/clips.zip")
    def video_zip(video_id: str, request: Request):
        """Tous les clips d'une vidéo en un fichier ZIP, avec titres, descriptions et hashtags dans un CSV."""
        import csv
        import io
        import tempfile
        import zipfile

        from starlette.background import BackgroundTask

        d = db()
        v = own_video(d, request, video_id)
        clips = [c for c in d.clips(video_id) if c["status"] not in ("rejete", "hors_duree")
                 and c["clip_path"] and Path(c["clip_path"]).exists()]
        if not clips:
            raise HTTPException(404, "Aucun clip à télécharger pour cette vidéo")
        size = sum(Path(c["clip_path"]).stat().st_size for c in clips)
        if shutil.disk_usage(cfg.data_dir).free < size + 1e9:
            raise HTTPException(507, "Le serveur manque de place pour préparer le ZIP : téléchargez les clips un par un")
        table = io.StringIO()
        out = csv.writer(table, delimiter=";")
        out.writerow(["fichier", "titre", "description", "hashtags", "durée (s)", "note", "sujet"])
        tmp = tempfile.NamedTemporaryFile(prefix="clips-", suffix=".zip", dir=cfg.subdir("tmp"), delete=False)
        tmp.close()
        used: set[str] = set()
        with zipfile.ZipFile(tmp.name, "w", zipfile.ZIP_STORED) as z:  # vidéos déjà compressées
            for n, c in enumerate(clips, 1):
                base = re.sub(r"[^\w\- ]+", "", (c["title"] or c["topic"] or "").strip(), flags=re.UNICODE)[:50].strip()
                name = f"{n:02d} - {base or 'clip'}.mp4"
                while name in used:
                    name = name.replace(".mp4", "-2.mp4")
                used.add(name)
                z.write(c["clip_path"], name)
                tags = " ".join("#" + t.lstrip("#") for t in json.loads(c["tags_json"] or "[]"))
                out.writerow([name, c["title"] or "", c["description"] or "", tags,
                              round(c["end"] - c["start"]), c["score"], c["topic"]])
            z.writestr("clips.csv", "\ufeff" + table.getvalue())  # BOM : accents lus par Excel
        stem = re.sub(r"[^\w\- ]+", "", (v["title"] or "clips").strip(), flags=re.UNICODE)[:50].strip() or "clips"
        track(request, "clips_zip", {"clips": len(clips)})
        return FileResponse(tmp.name, media_type="application/zip", filename=f"{stem} - Clipper.zip",
                            background=BackgroundTask(lambda: Path(tmp.name).unlink(missing_ok=True)))

    @app.post("/api/clip/{clip_id}/shorten")
    def api_shorten(clip_id: int, request: Request):
        """Clip écarté car trop long : Clipper le raccourcit à la durée maximale et le garde."""
        d = db()
        c = get_clip(d, clip_id, request)
        if c["status"] != "hors_duree" or not (c["reject_reason"] or "").startswith("Trop long"):
            raise HTTPException(409, "Ce clip n'est pas écarté pour sa longueur")
        if runner.busy_with(f"recut:{clip_id}"):
            raise HTTPException(409, "Le clip est déjà en préparation : patientez quelques secondes")
        refetch = source_gone(d, c)
        import sqlite3

        try:
            bounds.shorten_clip(cfg, d, clip_id)
        except sqlite3.IntegrityError:
            raise HTTPException(409, "Un clip identique existe déjà pour ce passage")

        def job(cf: Config, dd: DB) -> None:
            if refetch:
                refetch_or_explain(cf, dd, c["video_id"])
            v = dd.video(c["video_id"])
            if not dd.clip(clip_id)["titles_json"]:  # titres du clip (la vidéo garde son statut)
                try:
                    titles.make_titles(cf.for_format(v["format"]), dd, c["video_id"])
                finally:
                    dd.update_video(c["video_id"], status=v["status"])
            cut.cut_one(cf, dd, clip_id)
            thumbs.render_thumb(cf, dd, clip_id)
        runner.submit(f"recut:{clip_id}", f"Clip {clip_id} raccourci", job)
        return clip_dict(d.clip(clip_id))

    @app.post("/api/clip/{clip_id}/text")
    async def api_clip_text(clip_id: int, request: Request):
        """Texte sur la vidéo : où mettre les sous-titres et le titre, ou rien (montage fait ailleurs)."""
        d = db()
        c = get_clip(d, clip_id, request)
        if c["status"] in ("programme", "upload_en_cours"):
            raise HTTPException(409, "Ce clip est déjà envoyé sur YouTube : il ne peut plus être modifié")
        body = await request.json()
        sub_pos, title_pos = body.get("sub_pos"), body.get("title_pos")
        if sub_pos not in cut.TEXT_POSITIONS or title_pos not in cut.TEXT_POSITIONS:
            raise HTTPException(400, "Position inconnue")
        title = " ".join(str(body.get("title") or "").split())[:80]
        if title_pos != "aucun" and not title:
            raise HTTPException(400, "Écrivez le titre à afficher sur la vidéo")
        hook = selection.clean_hook(body["hook"]) if "hook" in body else cut.hook_text(c)
        frame = {}
        if "framing" in body:
            if body["framing"] not in framing.LAYOUTS or body.get("frame_pos", "auto") not in (*framing.POSITIONS, "auto"):
                raise HTTPException(400, "Cadrage inconnu")
            frame = {"framing": None if body["framing"] == "auto" else body["framing"],
                     "frame_x": framing.POSITIONS.get(body.get("frame_pos", "auto"))}
        if runner.busy_with(f"recut:{clip_id}"):
            raise HTTPException(409, "Le clip est déjà en cours de modification : patientez quelques secondes")
        refetch = source_gone(d, c)
        d.update_clip(clip_id, sub_pos=sub_pos, title_pos=title_pos, overlay_title=title or None, hook=hook or None,
                      **frame)
        c = d.clip(clip_id)
        if c["clip_path"] and Path(c["clip_path"]).exists() and c["cut_sig"] == cut.clip_signature(c):
            return clip_dict(c)  # rien n'a changé

        def job(cf: Config, dd: DB) -> None:
            if refetch:
                refetch_or_explain(cf, dd, c["video_id"])
            cut.cut_one(cf, dd, clip_id)
        runner.submit(f"recut:{clip_id}", f"Texte du clip {clip_id}", job)
        return clip_dict(d.clip(clip_id))

    # --- Réglages : clés et connexion YouTube (écrits dans .env, jamais affichés) ---
    secret_names = ["DEEPGRAM_API_KEY", "ANTHROPIC_API_KEY", "STRIPE_SECRET_KEY", "YOUTUBE_API_KEY", "RESEND_API_KEY",
                    "COMPOSIO_API_KEY", "STRIPE_WEBHOOK_SECRET"]

    def public_base(request: Request) -> str:
        """Adresse publique du site (derrière le proxy de l'hébergeur, la requête arrive en http)."""
        if os.environ.get("PUBLIC_URL"):
            return os.environ["PUBLIC_URL"].rstrip("/")
        if os.environ.get("RAILWAY_PUBLIC_DOMAIN"):
            return "https://" + os.environ["RAILWAY_PUBLIC_DOMAIN"]
        proto = request.headers.get("x-forwarded-proto", request.url.scheme)
        host = request.headers.get("x-forwarded-host", request.headers.get("host", request.url.netloc))
        return f"{proto}://{host}"

    # --- Assistant Clipper (contact unique des clients) -----------------------------------
    GUEST_COOKIE = "clipper_guest"

    def support_owner(request: Request) -> tuple[int | None, str | None]:
        user = request.state.user
        if user is not None:
            return user["id"], None
        guest = request.cookies.get(GUEST_COOKIE, "")
        return None, guest if re.fullmatch(r"[0-9a-f]{32}", guest) else None

    @app.get("/assistant", response_class=HTMLResponse)
    def assistant_page(request: Request):
        uid, guest = support_owner(request)
        new_guest = None
        if uid is None and guest is None:
            import secrets as _secrets
            guest = new_guest = _secrets.token_hex(16)
        resp = templates.TemplateResponse(request, "assistant.html", {
            "nav": "aide", "user": request.state.user, "thread": assistant.thread(db(), uid, guest),
            "subject": request.query_params.get("sujet", "")[:300],
        })
        if new_guest:
            resp.set_cookie(GUEST_COOKIE, new_guest, max_age=180 * 86400, httponly=True, samesite="lax",
                            secure=cfg.server_mode)
        return resp

    @app.get("/api/assistant")
    def api_assistant_thread(request: Request):
        uid, guest = support_owner(request)
        if uid is None and guest is None:
            return {"thread": []}
        return {"thread": assistant.thread(db(), uid, guest)}

    @app.post("/api/assistant")
    async def api_assistant(request: Request):
        uid, guest = support_owner(request)
        if uid is None and guest is None:
            raise HTTPException(400, "Rechargez la page pour démarrer la conversation")
        body = await request.json()
        d = db()
        try:
            r = await run_in_threadpool(assistant.ask, cfg, d, request.state.user, guest,
                                        str(body.get("message", "")), watch.links_ok(cfg))
            track(request, "assistant_question", {"transmis_equipe": bool(isinstance(r, dict) and r.get("escalated"))})
            return r
        except assistant.AssistantError as exc:
            raise HTTPException(400, str(exc))

    @app.get("/messages", response_class=HTMLResponse)
    def messages_page(request: Request):
        need_admin(request)
        d = db()
        threads = [dict(t) for t in d.support_threads()]
        uid = request.query_params.get("u")
        guest = request.query_params.get("g")
        current = None
        if uid or guest:
            owner = (int(uid), None) if uid and uid.isdigit() else (None, guest)
            current = {"user_id": owner[0], "guest": owner[1],
                       "email": (d.user(owner[0]) or {"email": "?"})["email"] if owner[0] else "Visiteur sans compte",
                       "thread": assistant.thread(d, *owner),
                       "devices": devices.active(d, owner[0]) if owner[0] else [],
                       "swaps_left": devices.swaps_left(cfg, d, owner[0]) if owner[0] else 0}
        return templates.TemplateResponse(request, "messages.html", {
            "nav": "messages", "threads": threads, "current": current})

    @app.post("/api/messages/reply")
    async def api_messages_reply(request: Request):
        need_admin(request)
        body = await request.json()
        uid = body.get("user_id")
        try:
            assistant.reply(cfg, db(), int(uid) if uid not in (None, "") else None, body.get("guest") or None,
                            str(body.get("text", "")))
        except assistant.AssistantError as exc:
            raise HTTPException(400, str(exc))
        return {"ok": True}

    @app.post("/api/admin/password-reset")
    async def api_password_reset(request: Request):
        """Mot de passe oublié : l'équipe pose un mot de passe provisoire et le donne au client."""
        need_admin(request)
        body = await request.json()
        try:
            temp = accounts.reset_password(db(), str(body.get("email", "")))
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        get_logger("web").info("Mot de passe provisoire posé pour %s", body.get("email"))
        return {"ok": True, "password": temp}

    @app.post("/api/admin/gift")
    async def api_admin_gift(request: Request):
        """L'équipe offre une offre (Pro 12 mois par défaut) ; crée le compte si besoin et renvoie
        le mot de passe provisoire à donner au client."""
        need_admin(request)
        body = await request.json()
        d = db()
        try:
            uid, password = accounts.gift_plan(cfg, d, str(body.get("email", "")), str(body.get("plan", "pro")),
                                               int(body.get("months", 12) or 12))
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        amb_pct = ambassador.appoint(cfg, d, uid) if body.get("ambassador", True) else 0.0
        user = d.user(uid)
        code = growth.ref_code(d, user)  # lien de parrainage personnel prêt tout de suite
        plan_name = accounts.plans(cfg)[user["plan"]].get("name", user["plan"])
        until = local_dt(user["period_end"])[:10]
        get_logger("web").info("Offre %s offerte à %s jusqu'au %s", user["plan"], user["email"], until)
        title = f"🎁 Offre {plan_name} offerte jusqu'au {until}" + (" · vous êtes ambassadeur" if amb_pct else "")
        try:
            notify.notify(cfg, d, uid, title, "Elle est active dès maintenant, sans rien à payer.", "/compte")
        except Exception as exc:  # noqa: BLE001
            get_logger("web").warning("Notification d'abonnement offert : %s", exc)
        mailed = False
        try:
            mailed = await run_in_threadpool(mailer.gift_welcome, cfg, user, plan_name, until, password,
                                             f"{public_base(request)}/r/{code}", amb_pct)
        except Exception as exc:  # noqa: BLE001
            get_logger("web").warning("E-mail d'abonnement offert : %s", exc)
        return {"ok": True, "email": user["email"], "password": password, "until": until, "plan": plan_name,
                "ambassador": bool(amb_pct), "mailed": bool(mailed)}

    @app.post("/api/admin/user/{user_id}/devices/reset")
    def api_devices_reset(request: Request, user_id: int):
        """L'équipe autorise le client à se connecter sur un nouvel appareil."""
        need_admin(request)
        d = db()
        if not d.user(user_id):
            raise HTTPException(404, "Client inconnu")
        devices.reset(d, user_id)
        return {"ok": True}

    # --- Coller un lien (YouTube, TikTok…) : ouvert dès qu'un proxy est réglé ----------------
    @app.get("/lien", response_class=HTMLResponse)
    def link_page(request: Request):
        user = request.state.user
        return templates.TemplateResponse(request, "lien.html", {
            "nav": "home", "user": user, "links_ok": watch.links_ok(cfg), "usage": usage(db(), user),
        })

    @app.get("/aide/cookies", response_class=HTMLResponse)
    def help_cookies(request: Request):
        need_admin(request)
        return templates.TemplateResponse(request, "aide_cookies.html", {"nav": "settings"})

    @app.get("/aide/recuperer-video", response_class=HTMLResponse)
    def help_video(request: Request):
        return templates.TemplateResponse(request, "aide_video.html", {"nav": "aide"})

    def stripe_status() -> dict:
        """État réel de la clé Stripe pour Réglages (avant : « ✓ » dès qu'une clé, même fausse, existait)."""
        k = (os.environ.get("STRIPE_SECRET_KEY") or "").strip()
        if not k:
            return {"stripe_state": "absente", "stripe_prefix": ""}
        if not k.startswith(("sk_", "rk_")):
            return {"stripe_state": "mauvaise", "stripe_prefix": k[:3]}
        if maintenance._state.get("stripe_down"):
            return {"stripe_state": "refusee", "stripe_prefix": ""}
        return {"stripe_state": "ok", "stripe_prefix": ""}

    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request):
        need_admin(request)
        keys = {n: bool(os.environ.get(n, "").strip()) for n in secret_names}
        d = db()
        clients = [{"email": u["email"], "plan": (accounts.plans(cfg).get(u["plan"] or "", {}) or {}).get("name", "—"),
                    "billing": {"month": "mensuel", "year": "annuel", accounts.GIFT: "offert"}.get(u["billing"] or "", ""),
                    "active": accounts.is_active(u), "used_h": accounts.used_seconds(d, u["id"]) / 3600,
                    "credits": accounts.used_credits(cfg, d, u["id"]),
                    "created": local_dt(u["created_at"])} for u in d.users() if not u["is_admin"]]
        free, used = maintenance.disk_usage(cfg)
        return templates.TemplateResponse(request, "settings.html", {
            "nav": "settings", "links_ok": watch.links_ok(cfg), "watch_channel": cfg.get("watch.channel") or "",
            "watch_on": bool(cfg.get("watch.since")), "keys": keys, "public_base": public_base(request), "mail_from": mailer.sender(cfg), "mail_via": mailer.via(cfg),
            "admin_to": cfg.get("email.admin_to", "") or "", "daily_recap": bool(cfg.get("email.daily_recap", True)),
            "sheets": [{"name": n, "label": lbl, "url": f"{public_base(request)}/export/{n}.csv?k={sheets.token(key)}"}
                       for n, lbl in sheets.TABLES.items()],
            "legal": cfg.get("legal", {}) or {}, "youtube_secret": youtube.client_secret_path(cfg).exists(),
            "youtube_connected": youtube.token_path(cfg).exists(),
            "ant_login": shutil.which("ant") is not None, "server": cfg.server_mode,
            "redirect_uri": oauth_base(request) + "/oauth/callback",
            "slots": ", ".join(cfg.get("publish.slots", ["18:00"])),
            "playlist_id": cfg.get("publish.playlist_id") or "",
            "auto_publish": cfg.get("publish.auto_admin", False),
            "proxy_set": bool(cfg.get("ingest.proxy") or os.environ.get("CLIPPER_PROXY")),
            "ck": cookie_store.status(cfg),
            "proxy_mode": cfg.get("ingest.proxy_mode", "secours"),
            "proxy_max_height": int(cfg.get("ingest.proxy_max_height", 720)),
            "disk_free_gb": free / 1e9, "disk_used_gb": used / 1e9, "clients": clients,
            "health": maintenance.last_health(cfg), **stripe_status(),
            "plans": accounts.plans(cfg),
            "biz": business.settings(cfg), "scenes": scenes.state(cfg),
        })

    @app.get("/scene/{name}.jpg")
    def scene_image(name: str):
        """Photo de la page d'accueil envoyée par l'administrateur (publique)."""
        slot, _, variant = name.partition("-")
        p = scenes.custom_path(cfg, slot, "-m" if variant == "m" else "") if slot in scenes.SLOTS and variant in ("", "m") else None
        if not p or not p.exists():
            raise HTTPException(404, "Image introuvable")
        return FileResponse(p, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=31536000"})

    @app.put("/api/admin/scene/{slot}")
    async def api_scene_upload(request: Request, slot: str):
        need_admin(request)
        try:
            scenes.save(cfg, slot, await request.body())
        except scenes.SceneError as e:
            raise HTTPException(400, str(e))
        return {"ok": True, "url": scenes.url(cfg, slot, "-m")}

    @app.post("/api/admin/scene/{slot}/delete")
    def api_scene_delete(request: Request, slot: str):
        need_admin(request)
        try:
            scenes.remove(cfg, slot)
        except scenes.SceneError as e:
            raise HTTPException(400, str(e))
        return {"ok": True, "url": scenes.url(cfg, slot, "-m")}

    @app.post("/api/settings/key")
    async def api_set_key(request: Request):
        need_admin(request)
        body = await request.json()
        name, value = body.get("name"), str(body.get("value", "")).strip()
        if name not in secret_names:
            raise HTTPException(400, "Clé inconnue")
        if not value or any(c.isspace() for c in value):
            raise HTTPException(400, "Clé vide ou invalide (pas d'espaces)")
        mode = None
        if name == "STRIPE_SECRET_KEY":  # vérifiée tout de suite : une mauvaise clé bloque tous les paiements
            try:
                mode = billing.check_key(value)
            except billing.BillingError as exc:
                get_logger("web").warning("Clé Stripe refusée à l'enregistrement : %s", exc)
                raise HTTPException(400, str(exc))
            except Exception:  # noqa: BLE001  (Stripe injoignable : on enregistre quand même)
                pass
        set_env_value(cfg.env_path, name, value)
        os.environ[name] = value
        if mode:
            maintenance._state["stripe_down"] = False
            get_logger("web").info("Clé Stripe enregistrée et vérifiée (mode %s)", mode)
            return {"ok": True, "message": f"Clé Stripe vérifiée : paiements actifs (mode {mode})"}
        return {"ok": True}

    @app.post("/api/settings/email")
    async def api_settings_email(request: Request):
        """Adresse d'expéditeur des e-mails, et envoi d'un e-mail de test."""
        need_admin(request)
        body = await request.json()
        sender = str(body.get("from", "")).strip()
        if sender:
            if "@" not in sender or len(sender) > 200:
                raise HTTPException(400, "Adresse d'expéditeur invalide (exemple : Clipper <bonjour@votre-domaine.fr>)")
            cfg.save_override("email.from", sender)
        if "admin_to" in body:
            admin_to = str(body.get("admin_to", "")).strip()
            if admin_to and ("@" not in admin_to or len(admin_to) > 200):
                raise HTTPException(400, "Adresse du récap invalide")
            cfg.save_override("email.admin_to", admin_to)
        if "daily_recap" in body:
            cfg.save_override("email.daily_recap", bool(body.get("daily_recap")))
        to = str(body.get("test_to", "")).strip()
        if to:
            if not mailer.enabled(cfg):
                raise HTTPException(400, "Enregistrez d'abord la clé Composio (Gmail) ou la clé Resend")
            try:
                mailer.test_email(cfg, to)
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(400, str(exc))
        return {"ok": True, "from": mailer.sender(cfg)}

    @app.post("/api/settings/youtube-secret")
    async def api_youtube_secret(request: Request):
        need_admin(request)
        text = (await request.json()).get("content", "")
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            raise HTTPException(400, "Ce fichier n'est pas un JSON valide")
        wanted = "web" if cfg.server_mode else "installed"
        if wanted not in data:
            kind = "Application Web" if cfg.server_mode else "Application de bureau"
            raise HTTPException(400, f"Fichier inattendu : créez un ID client OAuth de type « {kind} »")
        youtube.client_secret_path(cfg).write_text(json.dumps(data), encoding="utf-8")
        return {"ok": True}

    @app.post("/api/settings/youtube-connect")
    def api_youtube_connect(request: Request):
        need_admin(request)
        if cfg.server_mode:
            return {"redirect": "/oauth/start"}

        def job(c: Config, d: DB) -> None:
            youtube.YouTube(c)  # ouvre le navigateur pour l'autorisation si besoin
            get_logger("web").info("Chaîne YouTube connectée")
        runner.submit("youtube-connect", "Connexion à YouTube", job)
        return {"ok": True}

    def youtube_owner(request: Request) -> int | None:
        """Chaîne concernée par la connexion : None pour l'administrateur, l'id du client Pro sinon."""
        user = request.state.user
        if user and user["is_admin"]:
            return None
        if not accounts.has_youtube(cfg, user):
            raise HTTPException(403, "La publication sur votre chaîne YouTube fait partie de l'offre Pro")
        return user["id"]

    @app.get("/oauth/start")
    def oauth_start(request: Request):
        owner = youtube_owner(request)
        if not youtube.client_secret_path(cfg).exists():
            if owner is not None:
                return RedirectResponse("/compte?youtube=bientot", status_code=303)
            raise HTTPException(400, "Déposez d'abord le fichier d'accès Google dans Réglages")
        return RedirectResponse(youtube.start_web_auth(cfg, oauth_base(request) + "/oauth/callback", owner,
                                                       back=public_base(request)))

    def oauth_base(request: Request) -> str:
        """Adresse enregistrée chez Google pour le retour de connexion (`CLIPPER_OAUTH_URL`) : le site
        peut changer de domaine sans toucher à la console Google. Par défaut, l'adresse du site."""
        return (os.environ.get("CLIPPER_OAUTH_URL") or public_base(request)).rstrip("/")

    @app.get("/oauth/callback")
    def oauth_callback(request: Request):
        # Public : Google peut revenir sur une autre adresse que celle du site, où la personne n'a pas de
        # session. Le propriétaire est retrouvé par l'état secret de la connexion en cours.
        saved = youtube.find_state(cfg, request.query_params.get("state", ""))
        if saved is not None and "owner" in saved:
            owner = saved["owner"]
        elif request.state.user is not None:
            owner = youtube_owner(request)
        else:
            return RedirectResponse("/login", status_code=303)
        site = ((saved or {}).get("back") or public_base(request)).rstrip("/")
        back = ("/settings" if owner is None else "/compte")
        # Adresse complète : Google a pu revenir sur un autre domaine que celui où la personne est connectée.
        back_url = ((saved or {}).get("back") or "").rstrip("/") + back
        if request.query_params.get("error"):
            return RedirectResponse(f"{back_url}?youtube=refuse")
        base = oauth_base(request)
        try:
            youtube.finish_web_auth(cfg, base + "/oauth/callback", f"{base}/oauth/callback?{request.url.query}",
                                    owner)
        except Exception as exc:  # noqa: BLE001
            get_logger("web").error("Connexion YouTube : %s", exc)
            return RedirectResponse(f"{back_url}?youtube=erreur")
        base = site
        if owner is not None:
            channel_id, name = "", ""
            try:
                quota.spend(cfg, db(), "list")
                channel_id, name = youtube.YouTube(cfg, user_id=owner).channel_info()
            except Exception as exc:  # noqa: BLE001
                get_logger("web").warning("Chaîne du client %s : %s", owner, exc)
            d = db()
            d.update_user(owner, yt_channel=name or "Ma chaîne", yt_channel_id=channel_id or None,
                          yt_since=watch.since_now())
            # Le « bot » : YouTube prévient Clipper dès que le client publie une vidéo.
            websub.subscribe(cfg, d, d.user(owner), key, base)
        get_logger("web").info("Chaîne YouTube connectée%s", "" if owner is None else f" (client {owner})")
        return RedirectResponse(f"{back_url}?youtube=ok")

    @app.post("/api/account/auto-publish")
    async def api_auto_publish(request: Request):
        """Offre Pro : publier tout seul les N meilleurs clips de chaque nouvelle vidéo (0 = non)."""
        owner = youtube_owner(request)
        if owner is None:
            raise HTTPException(400, "Réservé aux clients Pro")
        n = int((await request.json()).get("count", 0))
        if not 0 <= n <= 5:
            raise HTTPException(400, "Choisissez entre 0 et 5 clips")
        db().update_user(owner, auto_pub=n)
        return {"ok": True}

    @app.post("/api/review")
    async def api_review(request: Request):
        body = await request.json()
        user = request.state.user
        if user["is_admin"]:
            raise HTTPException(400, "Les avis sont réservés aux clients")
        try:
            reviews.save(db(), user, body.get("rating"), str(body.get("text", "")), str(body.get("name", "")))
        except reviews.ReviewError as exc:
            raise HTTPException(400, str(exc))
        automation.admin_alert(cfg, db(), f"avis-{user['id']}", "⭐ Nouvel avis client",
                               "Un client a laissé un avis : publiez-le depuis Résultats.", "/resultats#avis")
        return {"ok": True}

    @app.post("/api/admin/review/{review_id}")
    async def api_admin_review(request: Request, review_id: int):
        need_admin(request)
        try:
            reviews.moderate(db(), review_id, str((await request.json()).get("status", "")))
        except reviews.ReviewError as exc:
            raise HTTPException(400, str(exc))
        return {"ok": True}

    @app.post("/api/account/caption-style")
    async def api_caption_style(request: Request):
        """Style des sous-titres incrustés dans les prochains clips."""
        style = str((await request.json()).get("style", ""))
        if style not in cut.CAPTION_STYLES:
            raise HTTPException(400, "Style inconnu")
        db().update_user(request.state.user["id"], caption_style=style)
        return {"ok": True}

    @app.post("/api/account/captions")
    async def api_captions(request: Request):
        """Réglages des sous-titres : couleur, taille, gros mots masqués, dictionnaire personnel."""
        body = await request.json()
        color, size = str(body.get("color", "style")), str(body.get("size", "normal"))
        if color not in captions.COLORS or size not in captions.SIZES:
            raise HTTPException(400, "Réglage inconnu")
        fixes = captions.parse_dictionary(str(body.get("dictionary", ""))[:8000])
        db().update_user(request.state.user["id"],
                         caption_opts=json.dumps({"color": color, "size": size, "mask": bool(body.get("mask"))}),
                         word_fix=captions.dictionary_text(fixes) or None)
        return {"ok": True, "count": len(fixes)}

    @app.post("/api/account/rhythm")
    async def api_rhythm(request: Request):
        """Rythme des prochains clips : blancs gardés, raccourcis, ou rythme serré."""
        mode = str((await request.json()).get("mode", ""))
        if mode not in cut.TRIM_MODES:
            raise HTTPException(400, "Réglage inconnu")
        db().update_user(request.state.user["id"], trim_mode=mode)
        return {"ok": True}

    @app.put("/api/account/logo")
    async def api_logo_upload(request: Request):
        """Logo du client (PNG, JPEG ou WebP, 3 Mo au plus) incrusté en haut à droite de ses prochains clips."""
        data = await request.body()
        if not data or len(data) > 3_000_000:
            raise HTTPException(400, "Choisissez une image de 3 Mo au plus")
        from io import BytesIO

        from PIL import Image, UnidentifiedImageError
        try:
            img = Image.open(BytesIO(data))
            img.load()
        except (UnidentifiedImageError, OSError):
            raise HTTPException(400, "Ce fichier n'est pas une image lisible (PNG, JPEG ou WebP)")
        img = img.convert("RGBA")
        img.thumbnail((600, 600))
        out = cfg.subdir("logos") / f"{request.state.user['id']}.png"
        img.save(out, "PNG", optimize=True)
        return {"ok": True}

    @app.post("/api/account/logo/delete")
    def api_logo_delete(request: Request):
        (cfg.subdir("logos") / f"{request.state.user['id']}.png").unlink(missing_ok=True)
        return {"ok": True}

    @app.get("/compte/logo.png")
    def account_logo(request: Request):
        path = cfg.subdir("logos") / f"{request.state.user['id']}.png"
        if not path.exists():
            raise HTTPException(404, "Aucun logo")
        return FileResponse(path, media_type="image/png", headers={"Cache-Control": "no-store"})

    @app.get("/clip/{clip_id}/sous-titres.srt")
    def clip_srt(clip_id: int, request: Request):
        """Sous-titres du clip en .srt (CapCut, Premiere, YouTube), corrigés par le dictionnaire."""
        d = db()
        c = get_clip(d, clip_id, request)
        try:
            words = cut.clip_words(d, c)
        except RuntimeError:
            raise HTTPException(404, "Ce clip n'a pas de sous-titres")
        text = captions.to_srt(cut.caption_groups(words, c["start"], c["end"]))
        if not text:
            raise HTTPException(404, "Ce clip n'a pas de paroles à sous-titrer")
        name = re.sub(r"[^\w\- ]+", "", (c["title"] or c["topic"] or "").strip(), flags=re.UNICODE)[:60].strip()
        return Response(text, media_type="application/x-subrip; charset=utf-8", headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote((name or 'clip') + ' - sous-titres.srt')}"})

    @app.post("/api/youtube/disconnect")
    def api_youtube_disconnect(request: Request):
        owner = youtube_owner(request)
        if owner is None:
            raise HTTPException(400, "Réglages → Chaîne YouTube pour la chaîne de l'administrateur")
        d = db()
        websub.subscribe(cfg, d, d.user(owner), key, public_base(request), mode="unsubscribe")
        youtube.token_path(cfg, owner).unlink(missing_ok=True)
        d.update_user(owner, yt_channel=None, yt_channel_id=None, yt_since=None, websub_until=None)
        return {"ok": True}

    # --- Alertes YouTube en temps réel (offre Pro) ---------------------------------
    @app.get("/websub/{user_id}")
    def websub_verify(user_id: int, request: Request):
        """Le hub de Google vérifie qu'on a bien demandé l'abonnement : on renvoie hub.challenge."""
        q = request.query_params
        u = db().user(user_id)
        expected = websub.topic(u["yt_channel_id"]) if u and u["yt_channel_id"] else None
        if q.get("hub.mode") == "unsubscribe" and q.get("hub.challenge"):
            return HTMLResponse(q["hub.challenge"], media_type="text/plain")
        if not expected or q.get("hub.topic") != expected or not q.get("hub.challenge"):
            raise HTTPException(404, "Abonnement inconnu")
        return HTMLResponse(q["hub.challenge"], media_type="text/plain")

    @app.post("/websub/{user_id}")
    async def websub_push(user_id: int, request: Request):
        """Alerte « nouvelle vidéo » : on l'ajoute et on lance le traitement tout de suite."""
        body = await request.body()
        if not websub.valid_signature(key, user_id, body, request.headers.get("x-hub-signature")):
            return JSONResponse({"ok": False}, status_code=202)  # signature fausse : ignorée sans indice
        d = db()
        u = d.user(user_id)
        if not u or not accounts.has_youtube(cfg, u) or not u["yt_channel_id"]:
            return {"ok": True}
        added = [vid for v in websub.parse(body)
                 if v["channel_id"] == u["yt_channel_id"]
                 and (vid := watch.add_channel_video(cfg, d, u, v)) not in (None, "full")]
        if added and watch.links_ok(cfg):
            runner.submit("pipeline", "Traitement des vidéos", run_pipeline)
        return {"ok": True, "added": len(added)}

    # --- Notifications sur le téléphone ---------------------------------------------
    @app.get("/api/push/key")
    def api_push_key():
        return {"key": notify.public_key(cfg)}

    @app.post("/api/push/subscribe")
    async def api_push_subscribe(request: Request):
        sub = await request.json()
        keys = sub.get("keys") or {}
        endpoint = str(sub.get("endpoint", ""))
        if not endpoint.startswith("https://") or not keys.get("p256dh") or not keys.get("auth"):
            raise HTTPException(400, "Abonnement aux notifications invalide")
        db().add_push_sub(request.state.user["id"], endpoint, keys["p256dh"], keys["auth"])
        return {"ok": True}

    @app.post("/api/push/test")
    def api_push_test(request: Request):
        n = notify.notify(cfg, db(), request.state.user["id"], "🔔 Notifications activées",
                          "Clipper vous préviendra dès que vos clips sont prêts.", "/")
        if not n:
            raise HTTPException(409, "Aucun appareil n'a reçu la notification : réactivez-les sur ce téléphone")
        return {"ok": True}

    @app.post("/api/clip/{clip_id}/youtube")
    def api_clip_youtube(clip_id: int, request: Request):
        """Offre Pro : « Publier sur YouTube » envoie le clip sur la chaîne du client, prêt à être vu."""
        user = request.state.user
        if user["is_admin"]:
            raise HTTPException(400, "Administrateur : validez le clip, il part dans votre file de publication")
        owner = youtube_owner(request)
        if not youtube.token_path(cfg, owner).exists():
            raise HTTPException(409, "Connectez d'abord votre chaîne YouTube (page Compte)")
        d = db()
        c = get_clip(d, clip_id, request)
        if c["status"] in ("valide", "upload_en_cours", "programme"):
            return {"ok": True, "status": c["status"], "message": "Déjà envoyé sur votre chaîne"}
        if not c["clip_path"] or not Path(c["clip_path"]).exists():
            raise HTTPException(409, "Ce clip n'est plus disponible")
        d.update_clip(clip_id, status="valide", queued_at=now())

        def job(jc: Config, jd: DB) -> None:
            publish.publish(jc, jd, user_id=owner)
        runner.submit(f"publish-user:{owner}", "Publication sur la chaîne du client", job)
        soon = quota.can_spend(cfg, d, quota.cost(cfg, "upload"))
        return {"ok": True, "status": "valide", "message":
                "Envoi en cours : le clip sera en ligne sur votre chaîne dans 15 minutes environ." if soon else
                "Limite d'envois YouTube du jour atteinte : votre clip partira automatiquement demain matin."}

    @app.post("/api/settings/test-youtube")
    def api_test_youtube(request: Request):
        """Essaie de lire une vidéo YouTube publique : avec les cookies seuls, puis par le proxy."""
        need_admin(request)
        from .. import cookies
        from ..selftest import TEST_URL, _try

        lines, ok_any = [], False
        has_cookies, proxy = cookies.path(cfg).exists(), ingest.proxy_url(cfg)
        if has_cookies or not proxy:
            res = _try(cfg, TEST_URL, "default", download=False, use_proxy=False)
            ok = res.startswith("OK")
            ok_any |= ok
            if has_cookies:
                if ok:
                    cookies.mark(cfg, True)
                elif cookies.looks_rejected(res):
                    cookies.mark(cfg, False, res)
                lines.append("Cookies : ✓ YouTube accepte" if ok else "Cookies : ✗ YouTube les refuse (à renouveler)")
            else:
                lines.append("Sans cookies ni proxy : ✓ YouTube accepte" if ok else "Sans cookies ni proxy : ✗ YouTube bloque le serveur")
        if proxy:
            res = _try(cfg, TEST_URL, "default", download=False, use_proxy=True)
            ok = res.startswith("OK")
            ok_any |= ok
            lines.append("Proxy : ✓ fonctionne" if ok else "Proxy : ✗ " + (
                "adresse, identifiant ou crédit à vérifier" if not ingest._blocked(Exception(res)) else "bloqué par YouTube"))
        return {"ok": ok_any, "message": " · ".join(lines), "links_ok": watch.links_ok(cfg)}

    @app.post("/api/settings/cookies")
    async def api_settings_cookies(request: Request):
        need_admin(request)
        from .. import cookies

        body = await request.json()
        if body.get("remove"):
            cookies.remove(cfg)
            return {"ok": True, "status": cookies.status(cfg)}
        try:
            st = cookies.save(cfg, str(body.get("content", "")))
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        return {"ok": True, "status": st}

    @app.post("/api/settings/publish")
    async def api_settings_publish(request: Request):
        need_admin(request)
        body = await request.json()
        if "slots" in body:
            slots = [x.strip() for x in str(body["slots"]).replace(";", ",").split(",") if x.strip()]
            if not slots or not all(re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", x) for x in slots):
                raise HTTPException(400, "Heures invalides : écrivez par exemple 12:00, 18:00")
            cfg.save_override("publish.slots", [x.zfill(5) for x in slots])
        if "playlist_id" in body:
            pid = str(body["playlist_id"]).strip()
            if "list=" in pid:
                pid = pid.split("list=", 1)[1].split("&")[0]  # URL de playlist collée en entier
            if pid and not re.fullmatch(r"[A-Za-z0-9_-]{10,64}", pid):
                raise HTTPException(400, "Identifiant de playlist invalide")
            cfg.save_override("publish.playlist_id", pid)
        if "auto" in body:
            cfg.save_override("publish.auto_admin", bool(body["auto"]))
        if "proxy" in body:
            proxy = str(body["proxy"]).strip()
            if proxy and not re.match(r"^(https?|socks5h?)://\S+:\d+/?$", proxy):
                raise HTTPException(400, "Adresse de proxy invalide : elle doit ressembler à http://identifiant:motdepasse@hote:port")
            cfg.save_override("ingest.proxy", proxy)
        if body.get("proxy_mode") in ("secours", "toujours"):
            cfg.save_override("ingest.proxy_mode", body["proxy_mode"])
        return {"ok": True}

    LEGAL_FIELDS = {"editor": 120, "status": 120, "siret": 20, "address": 250, "contact": 120, "phone": 30, "vat": 160, "director": 120}

    @app.post("/api/settings/legal")
    async def api_settings_legal(request: Request):
        """Informations de l'éditeur (mentions légales, CGV, confidentialité)."""
        need_admin(request)
        body = await request.json()
        for name, size in LEGAL_FIELDS.items():
            if name not in body:
                continue
            value = " ".join(str(body[name] or "").split())[:size]
            if name == "siret" and value and not re.fullmatch(r"\d{14}", value.replace(" ", "")):
                raise HTTPException(400, "Le SIRET compte 14 chiffres")
            if name == "contact" and value and "@" not in value:
                raise HTTPException(400, "Adresse e-mail de contact invalide")
            cfg.save_override(f"legal.{name}", value)
        return {"ok": True}

    @app.post("/api/settings/business")
    async def api_settings_business(request: Request):
        need_admin(request)
        body = await request.json()
        limits = {"hosting_eur": (0, 1000), "proxy_eur": (0, 1000), "vat_pct": (0, 30)}
        for name, (lo, hi) in limits.items():
            if name in body:
                try:
                    value = float(str(body[name]).replace(",", "."))
                except ValueError:
                    raise HTTPException(400, "Nombre invalide")
                if not lo <= value <= hi:
                    raise HTTPException(400, "Valeur hors limites")
                cfg.save_override(f"business.{name}", value)
        return {"ok": True}


    # --- Envoi direct d'un fichier vidéo (sans passer par YouTube) ----------------
    @app.put("/api/upload")
    async def api_upload(request: Request, name: str = "video.mp4", attach: str | None = None,
                         format: str = "paysage"):
        user = request.state.user
        need_active(user)
        if attach:
            own_video(db(), request, attach)
        max_bytes = float(cfg.get("storage.max_upload_gb", 8)) * 1e9
        suffix = Path(name).suffix.lower()
        if suffix not in (".mp4", ".mov", ".mkv", ".webm", ".m4v"):
            raise HTTPException(400, "Format non pris en charge (mp4, mov, mkv, webm)")
        tmp = cfg.subdir("uploads") / f"envoi-{os.getpid()}-{datetime.now().timestamp():.0f}{suffix}"
        size = 0
        with tmp.open("wb") as fh:
            async for chunk in request.stream():
                size += len(chunk)
                if size > max_bytes:
                    fh.close()
                    tmp.unlink(missing_ok=True)
                    raise HTTPException(413, "Fichier trop volumineux")
                fh.write(chunk)
        try:
            video_id = await run_in_threadpool(ingest.register_file, cfg, db(), tmp, name, None,
                                               attach or None, user, pick_format(format, user))
        except Exception as exc:  # noqa: BLE001
            tmp.unlink(missing_ok=True)
            raise HTTPException(400, str(exc))
        runner.submit("pipeline", "Traitement des vidéos", run_pipeline)
        track(request, "video_importee", {"source": "fichier", "format": pick_format(format, user),
                                           "taille_mo": round(size / 1e6)})
        return {"ok": True, "video_id": video_id}

    # --- Clipper pour un créateur : import d'un lien Drive / Dropbox ------------------
    @app.post("/api/import-link")
    async def api_import_link(request: Request):
        body = await request.json()
        url = str(body.get("url", "")).strip()
        name = str(body.get("creator_name", "")).strip()
        channel_url = str(body.get("channel_url", "")).strip()
        user = request.state.user
        fmt = pick_format(body.get("format"), user)
        need_active(user)
        if not body.get("authorized"):
            raise HTTPException(400, "Cochez la case : vous devez avoir l'autorisation du créateur")
        if not name:
            raise HTTPException(400, "Indiquez le nom du créateur")
        if not url.startswith("http"):
            raise HTTPException(400, "Collez le lien Google Drive ou Dropbox complet (https://…)")
        try:
            ingest.direct_link(url)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        credit = {"name": name, "channel_url": channel_url}

        def job(c: Config, d: DB) -> None:
            ingest.import_link(c, d, url, credit=credit, user=d.user(user["id"]), fmt=fmt)
            run_pipeline(c, d)
        runner.submit(f"lien:{url}", "Import de la vidéo du créateur", job)
        return {"ok": True}

    # --- Compte client et abonnement (Stripe) ------------------------------------------
    @app.get("/suivi", response_class=HTMLResponse)
    def posts_page(request: Request):
        """Tableau de suivi des publications faites à la main (TikTok, Instagram…)."""
        from datetime import date as _date

        user = request.state.user
        d = db()
        rows = posts.listing(d, user["id"])
        owner = "(v.user_id IS NULL OR v.user_id = ?)" if user["is_admin"] else "v.user_id = ?"
        clips = d.conn.execute(
            "SELECT c.id, c.title, c.topic, v.title AS vtitle FROM clips c JOIN videos v ON v.id = c.video_id "
            f"WHERE {owner} AND c.status NOT IN ('rejete','hors_duree') ORDER BY c.created_at DESC LIMIT 200",
            (user["id"],)).fetchall()
        return templates.TemplateResponse(request, "suivi.html", {
            "nav": "resultats", "user": user, "rows": rows, "t": posts.totals(rows), "platforms": posts.PLATFORMS,
            "today": _date.today().isoformat(),
            "clips": [{"id": c["id"], "label": (c["title"] or c["topic"] or "Clip")[:70]} for c in clips]})

    @app.post("/api/posts")
    async def api_post_add(request: Request):
        user = request.state.user
        try:
            pid = posts.add(db(), user["id"], await request.json(), is_admin=bool(user["is_admin"]))
        except posts.PostError as exc:
            raise HTTPException(400, str(exc))
        return {"ok": True, "id": pid}

    @app.post("/api/posts/{post_id}")
    async def api_post_update(request: Request, post_id: int):
        try:
            posts.update(db(), request.state.user["id"], post_id, await request.json())
        except posts.PostError as exc:
            raise HTTPException(400, str(exc))
        return {"ok": True}

    @app.post("/api/posts/{post_id}/delete")
    def api_post_delete(request: Request, post_id: int):
        posts.delete(db(), request.state.user["id"], post_id)
        return {"ok": True}

    @app.get("/suivi.csv")
    def posts_csv(request: Request):
        import csv
        import io

        buf = io.StringIO()
        w = csv.writer(buf, delimiter=";")
        w.writerow(["date", "clip", "plateforme", "compte", "vues", "revenus (€)", "lien"])
        for p in posts.listing(db(), request.state.user["id"]):
            w.writerow([p["posted_on"], p["clip_title"], p["platform_label"], p["account"], p["views"],
                        f"{p['revenue']:.2f}".replace(".", ","), p["url"]])
        return Response("\ufeff" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": "attachment; filename=suivi-clipper.csv"})

    @app.get("/resultats", response_class=HTMLResponse)
    def results_page(request: Request):
        """Résultats : clips créés, temps gagné et, pour les clips publiés par Clipper, vues YouTube."""
        user = request.state.user
        d = db()
        owner = results.owner_of(user)
        connected = youtube.token_path(cfg, owner).exists()
        refreshing = False
        if connected and results.stale(d, owner):
            def job(jc: Config, jd: DB) -> None:
                results.refresh(jc, jd, owner)
            refreshing = runner.submit(f"resultats:{owner}", "Relevé des vues YouTube", job) or \
                runner.busy_with(f"resultats:{owner}")
        r = results.summary(cfg, d, user)
        return templates.TemplateResponse(request, "resultats.html", {
            "b": business.summary(cfg, d) if user["is_admin"] else None,
            "g": {**growth.summary(cfg, d), "default_pct": int(cfg.get("growth.ambassador_pct", 25)),
                  "months": int(cfg.get("growth.ambassador_months", 12)), "rules": ambassador.rules(cfg),
                  "apps": ambassador.pending_reviews(d), "withdrawals": ambassador.admin_withdrawals(cfg, d),
                  "platforms": ambassador.PLATFORMS, "duration": ambassador.duration_text(cfg),
                  "payout_accounts": ambassador.payout_accounts_pending(cfg, d)} if user["is_admin"] else None,
            "nav": "resultats", "user": user, "r": r,
            "reviews": reviews.all_reviews(d) if user["is_admin"] else [],
            "yt": youtube_state(user), "admin_connected": bool(user["is_admin"]) and connected,
            "refreshing": refreshing, "stats_at": local_dt(r["stats_at"]) if r["stats_at"] else "",
        })

    def youtube_state(user) -> dict:
        """Offre Pro : la chaîne du client est-elle connectée ?"""
        allowed = bool(user) and not user["is_admin"] and accounts.has_youtube(cfg, user)
        connected = allowed and youtube.token_path(cfg, user["id"]).exists()
        return {"allowed": allowed, "connected": connected, "channel": (user["yt_channel"] if connected else "") or ""}

    @app.get("/compte", response_class=HTMLResponse)
    def account_page(request: Request):
        d = db()
        user = request.state.user
        message = None
        if request.query_params.get("session") and not user["is_admin"]:
            try:
                if confirm_and_announce(d, user, request.query_params["session"]):
                    message = "Merci ! Votre abonnement est actif : importez une vidéo depuis l'accueil pour créer vos clips."
            except billing.BillingError as exc:
                message = str(exc)
            user = d.user(user["id"])
        elif request.query_params.get("annule"):
            message = "Paiement annulé : rien n'a été débité."
        elif request.query_params.get("erreur"):
            message = request.query_params["erreur"]
        return templates.TemplateResponse(request, "compte.html", {
            "nav": "compte", "user": user, "usage": usage(d, user), "message": message,
            "caption_styles": {k: v[0] for k, v in cut.CAPTION_STYLES.items()},
            "caption_style": cut.caption_style(user["caption_style"]),
            "trim_mode": cut.owner_trim(user), "trim_labels": cut.TRIM_LABELS,
            "has_logo": (cfg.subdir("logos") / f"{user['id']}.png").exists(),
            "cap": captions.options(user), "cap_colors": captions.COLOR_LABELS, "cap_sizes": captions.SIZE_LABELS,
            "cap_dictionary": captions.dictionary_text(captions.options(user)["fixes"]),
            "my_devices": [] if user["is_admin"] else devices.active(d, user["id"]),
            "ref_link": "" if user["is_admin"] else f"{public_base(request)}/r/{growth.ref_code(d, user)}",
            "ref": None if user["is_admin"] else growth.referral_stats(d, user),
            "amb": growth.ambassador_stats(d, user["id"]) if user["affiliate_pct"] else None,
            "referral_on": bool(cfg.get("growth.referral", True)),
            "plan": accounts.plans(cfg).get(user["plan"] or "", {}), "billing_on": billing.enabled(),
            "wanted": request.query_params.get("offre", ""),
            "period_end": local_dt(user["period_end"]) if user["period_end"] else "",
            "auto_min_score": int(cfg.get("publish.auto_min_score", 70)),
            "auto_spacing": int(cfg.get("publish.customer_spacing_hours", 3)),
            "yt": youtube_state(user), "yt_msg": {
                "ok": "Chaîne YouTube connectée ✓ Vos prochaines vidéos seront clippées automatiquement.",
                "refuse": "Connexion YouTube annulée.",
                "erreur": "La connexion YouTube a échoué : réessayez dans un instant.",
                "bientot": "La connexion YouTube ouvre très bientôt : nous finalisons l'accès auprès de Google.",
            }.get(request.query_params.get("youtube", ""), ""),
        })

    @app.post("/api/account/password")
    async def api_password(request: Request):
        body = await request.json()
        try:
            accounts.change_password(db(), request.state.user, str(body.get("old", "")), str(body.get("new", "")))
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        return {"ok": True}

    @app.post("/api/account/delete")
    async def api_delete_account(request: Request):
        """Suppression du compte par le client (RGPD) : abonnement arrêté, tout est effacé."""
        body = await request.json()
        user = request.state.user
        if user["is_admin"]:
            raise HTTPException(400, "Le compte administrateur ne peut pas être supprimé")
        if not accounts.check_password(str(body.get("password", "")), user["pw_hash"]):
            raise HTTPException(400, "Mot de passe incorrect")
        d = db()
        if user["stripe_sub"] and user["sub_status"] in accounts.ACTIVE:
            try:
                await run_in_threadpool(billing.stripe_request, "DELETE", f"/subscriptions/{user['stripe_sub']}")
            except billing.BillingError as exc:
                raise HTTPException(502, f"Impossible d'arrêter l'abonnement pour l'instant ({exc}) : réessayez")
        if user["yt_channel_id"]:
            websub.subscribe(cfg, d, user, key, public_base(request), mode="unsubscribe")
        accounts.delete_account(cfg, d, user)
        get_logger("web").info("Compte %s supprimé à sa demande", user["id"])
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(auth.COOKIE)
        return resp

    @app.post("/api/checkout")
    async def api_checkout(request: Request):
        body = await request.json()
        user = request.state.user
        if user["is_admin"]:
            raise HTTPException(400, "Le compte administrateur n'a pas besoin d'abonnement")
        if accounts.is_active(user) and user["stripe_customer"]:
            return {"url": await run_in_threadpool(billing.portal_url, db(), user, public_base(request), cfg)}
        try:
            url = await run_in_threadpool(billing.checkout_url, cfg, db(), user, str(body.get("plan")),
                                          str(body.get("interval", "month")), public_base(request))
        except billing.StripeKeyError as exc:
            maintenance.stripe_key_alert(cfg, db())
            raise HTTPException(503, str(exc))
        except billing.BillingError as exc:
            raise HTTPException(400, str(exc))
        return {"url": url}

    @app.post("/api/portal")
    async def api_portal(request: Request):
        try:
            return {"url": await run_in_threadpool(billing.portal_url, db(), request.state.user, public_base(request), cfg)}
        except billing.BillingError as exc:
            raise HTTPException(400, str(exc))

    @app.get("/createur", response_class=HTMLResponse)
    def creator_page(request: Request):
        return templates.TemplateResponse(request, "createur.html", {"nav": "createur"})

    @app.post("/api/settings/watch")
    async def api_settings_watch(request: Request):
        need_admin(request)
        body = await request.json()
        channel = str(body.get("channel", "")).strip()
        enabled = bool(body.get("enabled")) and bool(channel)
        if not enabled:
            cfg.save_override("watch.since", "")
        elif channel != (cfg.get("watch.channel") or "") or not cfg.get("watch.since"):
            cfg.save_override("watch.since", watch.since_now())  # seules les vidéos publiées après comptent
        cfg.save_override("watch.channel", channel)
        return {"ok": True}

    # --- API : publication et statistiques -----------------------------------------
    @app.post("/api/publish")
    def api_publish(request: Request):
        need_admin(request)
        runner.submit("publish", "Publication YouTube", lambda c, d: publish.publish(c, d))
        return {"ok": True}

    @app.post("/api/stats")
    def api_stats(request: Request):
        need_admin(request)
        def job(c: Config, d: DB) -> None:
            stats.update(c, d)
            stats.export_csv(d, c.data_dir / "stats.csv")
        runner.submit("stats", "Relevé des statistiques", job)
        return {"ok": True}

    @app.get("/stats.csv")
    def stats_csv(request: Request):
        need_admin(request)
        path = stats.export_csv(db(), cfg.data_dir / "stats.csv")
        return FileResponse(path, filename=f"clipper-stats-{datetime.now(timezone.utc):%Y%m%d}.csv",
                            media_type="text/csv")

    from starlette.exceptions import HTTPException as StarletteHTTPException

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        """Les appels de l'interface reçoivent du JSON ; une page ouverte dans le navigateur, une vraie page."""
        wants_page = (request.method == "GET" and not request.url.path.startswith(("/api/", "/media/", "/static/"))
                      and "text/html" in request.headers.get("accept", ""))
        if wants_page:
            title = {404: "Page introuvable", 403: "Accès réservé"}.get(exc.status_code, "Un souci est survenu")
            message = exc.detail
            if exc.status_code == 404:
                message = "Cette page n'existe pas, ou ce que vous cherchez a été supprimé."
            return templates.TemplateResponse(request, "erreur.html", {"nav": "", "title": title, "message": message},
                                              status_code=exc.status_code)
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)

    return app
