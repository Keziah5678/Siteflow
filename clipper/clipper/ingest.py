"""Ingestion : expansion d'URL (vidéo / playlist / chaîne) et téléchargement via yt-dlp."""

from __future__ import annotations

import os
import re
import secrets
import subprocess
from pathlib import Path
from typing import Any

from .bounds import fmt_duration
from .config import Config
from .db import DB
from .log import get_logger

log = get_logger("ingestion")

# Champs de métadonnées conservés en base (le reste du JSON yt-dlp est volumineux).
META_FIELDS = ["id", "title", "channel", "channel_id", "channel_url", "duration", "upload_date",
               "description", "chapters", "tags", "webpage_url", "thumbnail", "language"]

_CHANNEL_RE = re.compile(r"youtube\.com/(@[^/?#]+|channel/[^/?#]+|c/[^/?#]+|user/[^/?#]+)/?$")


class _YdlLogger:
    """Redirige les messages de yt-dlp vers nos logs (évite les erreurs affichées en double)."""

    def debug(self, msg: str) -> None:
        log.debug("yt-dlp : %s", msg)

    def info(self, msg: str) -> None:
        log.debug("yt-dlp : %s", msg)

    def warning(self, msg: str) -> None:
        log.debug("yt-dlp (alerte) : %s", msg)

    def error(self, msg: str) -> None:
        log.debug("yt-dlp (erreur) : %s", msg)


def proxy_url(cfg: Config) -> str:
    return str(cfg.get("ingest.proxy") or os.environ.get("CLIPPER_PROXY") or "").strip()


def _ydl(cfg: Config, extra: dict[str, Any], use_proxy: bool = True):
    import yt_dlp  # import tardif : yt-dlp est lent à charger

    opts: dict[str, Any] = {"quiet": True, "no_warnings": True, "noprogress": True,
                            "logger": _YdlLogger()}
    # Si YouTube demande une connexion (« confirm you're not a bot ») :
    browser = cfg.get("ingest.cookies_from_browser")
    if browser:
        opts["cookiesfrombrowser"] = (browser,)  # cookies du navigateur local
    cookie_file = cfg.data_dir / "cookies.txt"
    if cookie_file.exists():
        opts["cookiefile"] = str(cookie_file)    # cookies YouTube déposés via la page Réglages
    proxy = proxy_url(cfg)
    if proxy and use_proxy:
        opts["proxy"] = proxy                    # serveur : passer par un proxy résidentiel
    opts.update(extra)
    return yt_dlp.YoutubeDL(opts)


# Erreurs qui viennent d'un blocage du serveur (et qu'un proxy peut contourner).
_BLOCK_HINTS = ("not a bot", "sign in to confirm", "cookies are no longer valid", "http error 403",
                "http error 429", "too many requests", "rate-limit", "rate limit",
                "not available in your country", "timed out", "unable to connect", "connection reset")


def _blocked(exc: Exception) -> bool:
    return any(k in str(exc).lower() for k in _BLOCK_HINTS)


def _is_youtube(url: str) -> bool:
    return bool(re.search(r"(youtube\.com|youtu\.be)", url or ""))


def _cookies_rejected(cfg: Config, exc: Exception) -> None:
    """YouTube refuse les cookies : ils sont marqués hors service et l'administrateur est prévenu."""
    from . import cookies

    cookies.mark(cfg, False, str(exc))
    log.warning("Cookies YouTube refusés : %s", str(exc)[:200])
    try:
        from . import automation

        automation.admin_alert(cfg, DB(cfg.db_path), "cookies", "🍪 Cookies YouTube à renouveler",
                               "YouTube refuse les cookies : les liens YouTube sont fermés aux clients "
                               "jusqu'au dépôt de nouveaux cookies (Réglages).", "/settings#cookies")
    except Exception as alert_exc:  # noqa: BLE001
        log.warning("Alerte cookies : %s", alert_exc)


def extract(cfg: Config, url: str, opts: dict[str, Any], download: bool) -> dict[str, Any]:
    """Lit (ou télécharge) une vidéo : d'abord sans proxy (cookies seulement), puis par le proxy
    en secours si le serveur est bloqué. Le proxy se paie au Go : on ne s'en sert que si besoin."""
    from . import cookies

    proxy = proxy_url(cfg)
    if not proxy:
        plan = [False]
    elif cfg.get("ingest.proxy_mode", "secours") == "toujours":
        plan = [True]
    else:
        plan = [False, True]
    with_cookies = cookies.path(cfg).exists() and _is_youtube(url)
    last: Exception | None = None
    for use_proxy in plan:
        attempt = dict(opts)
        if use_proxy and "format" in attempt:
            h = int(cfg.get("ingest.proxy_max_height", 1080))
            attempt["format"] = f"bv*[height<={h}]+ba/b[height<={h}]/bv*+ba/b"
        try:
            with _ydl(cfg, attempt, use_proxy=use_proxy) as ydl:
                info = ydl.extract_info(url, download=download)
            if with_cookies and not use_proxy:
                cookies.mark(cfg, True)
            if use_proxy:
                log.info("Lu par le proxy : %s", url)
            return info
        except Exception as exc:  # noqa: BLE001
            last = exc
            if with_cookies and not use_proxy and cookies.looks_rejected(str(exc)):
                _cookies_rejected(cfg, exc)
            if not _blocked(exc):
                break  # vidéo privée, supprimée… : inutile de payer le proxy
    assert last is not None
    raise _friendly(last) from last


BLOCKED_MSG = ("La plateforme refuse momentanément la lecture de ce lien. Réessayez un peu plus tard, "
               "ou importez le fichier de la vidéo depuis l'accueil.")


def _friendly(exc: Exception) -> Exception:
    """Remplace l'erreur technique de yt-dlp par une explication claire quand YouTube bloque."""
    text = str(exc).lower()
    if "not a bot" in text or "sign in to confirm" in text:
        return RuntimeError(BLOCKED_MSG)
    return exc


def classify_url(url: str) -> tuple[str, str]:
    """Renvoie (type, url normalisée). Une URL de chaîne pointe vers l'onglet Vidéos."""
    url = url.strip()
    if _CHANNEL_RE.search(url):
        return "chaine", url.rstrip("/") + "/videos"
    if re.search(r"youtube\.com/.*/(videos|streams)/?$", url):
        return "chaine", url
    if "list=" in url and "watch" not in url:
        return "playlist", url
    return "video", url


def expand(cfg: Config, url: str) -> tuple[str, list[dict[str, Any]]]:
    """Liste les vidéos derrière une URL, sans rien télécharger."""
    kind, norm = classify_url(url)
    info = extract(cfg, norm, {"extract_flat": "in_playlist", "skip_download": True}, download=False)
    if info.get("_type") in ("playlist", "multi_video"):
        if kind == "video":
            kind = "playlist"
        entries = [e for e in (info.get("entries") or []) if e and e.get("id")]
    else:
        entries = [info]
    videos = [{
        "id": e["id"],
        "url": e.get("webpage_url") or e.get("url") or f"https://www.youtube.com/watch?v={e['id']}",
        "title": e.get("title"),
        "duration": e.get("duration"),
    } for e in entries]
    return kind, videos


def add_url(cfg: Config, db: DB, url: str, user=None, fmt: str = "horizontal") -> tuple[int, int, int]:
    """Enregistre une URL (YouTube, TikTok, Instagram, Twitch, Vimeo…).

    Renvoie (ajoutées, doublons, ignorées car trop courtes). Pour un client (user non admin),
    une seule vidéo par lien et le forfait du mois est vérifié avant l'ajout.
    """
    from . import accounts

    kind, videos = expand(cfg, url)
    customer = user is not None and not user["is_admin"]
    if customer and len(videos) > 1:
        raise ValueError("Collez le lien d'une seule vidéo (pas d'une playlist ou d'un profil entier)")
    if not videos:
        raise ValueError("Aucune vidéo trouvée derrière ce lien")
    db.add_source(url, kind)
    min_duration = float(cfg.for_format(fmt).get("ingest.min_duration_s", 0) or 0)
    prefix = accounts.video_prefix(user)
    added = dupes = short = 0
    for v in videos:
        if v["duration"] and v["duration"] < min_duration:
            short += 1
            log.debug("Ignorée (trop courte, %ss) : %s", v["duration"], v["title"])
            if customer:
                raise ValueError(f"Vidéo trop courte ({int(v['duration'])} s) : il faut au moins "
                                 f"{int(min_duration)} s pour en tirer des clips")
            continue
        if customer:
            accounts.check_room(cfg, db, user, v["duration"] or 0)
        vid = prefix + re.sub(r"[^\w-]", "_", str(v["id"]))[:40]
        uid = user["id"] if user is not None else None
        ok = db.add_video(vid, v["url"], url, v["title"], v["duration"], user_id=uid, fmt=fmt)
        # Lien d'une seule vidéo déjà importée : on la refait (autre format, nouveau cadrage…)
        # sous un nouvel identifiant. Les playlists et les chaînes, elles, ignorent les doublons.
        n = 2
        while not ok and len(videos) == 1 and n <= 30:
            ok = db.add_video(f"{vid}-{n}", v["url"], url, v["title"], v["duration"], user_id=uid, fmt=fmt)
            n += 1
        if ok:
            added += 1
            log.info("Ajoutée : %s — %s", v["id"], v["title"] or "?")
        else:
            dupes += 1
            log.info("Déjà connue, ignorée : %s", v["id"])
    return added, dupes, short


def is_fragment(suffix: str) -> bool:
    """« .f137 », « .f251-3 » (flux image ou son avant fusion, parfois numéroté) : pas une vidéo finie."""
    import re

    return bool(re.fullmatch(r"\.f\d+(-\d+)?", suffix))


def find_downloaded(cfg: Config, video_id: str) -> Path | None:
    """Fichier vidéo complet déjà présent (les .part de yt-dlp ne comptent pas)."""
    for p in cfg.subdir("videos").glob(f"{video_id}.*"):
        if p.suffix not in (".mkv", ".mp4", ".webm"):
            continue
        middle = p.suffixes[:-1]  # « x.temp.mkv » (fusion en cours), « x.f137.mp4 » (flux avant fusion) : pas fini
        if any(m in (".temp", ".part") or is_fragment(m) for m in middle):
            continue
        return p
    return None


def download(cfg: Config, db: DB, video_id: str) -> Path:
    """Télécharge la vidéo (une seule fois) et stocke ses métadonnées."""
    existing = find_downloaded(cfg, video_id)
    row = db.video(video_id)
    if existing and row["meta_json"]:
        log.info("[%s] Déjà téléchargée : %s", video_id, existing.name)
        db.update_video(video_id, status="telechargee", file_path=str(existing), error=None)
        return existing

    from . import maintenance

    maintenance.ensure_space(cfg, db, keep_id=video_id)  # le volume du serveur est limité (5 Go)
    h = int(cfg.get("ingest.max_height", 1080))
    opts = {
        # Meilleure vidéo jusqu'à max_height + meilleur audio, fusionnés sans réencodage.
        "format": f"bv*[height<={h}]+ba/b[height<={h}]/bv*+ba/b",
        "merge_output_format": "mkv",
        "outtmpl": str(cfg.subdir("videos") / f"{video_id}.%(ext)s"),
        "retries": 10,
        "fragment_retries": 10,
        "continuedl": True,  # reprise d'un téléchargement interrompu
    }
    # Jamais remplir le disque : sans place, la base de données elle-même plante (assistant, comptes…).
    # Image + son puis fusion ≈ 2 × la taille : chaque flux a droit à la moitié de la place, moins 1 Go de réserve.
    import shutil

    budget = (shutil.disk_usage(cfg.data_dir).free - 1e9) / 2
    opts["max_filesize"] = int(max(budget, 50e6))
    log.info("[%s] Téléchargement (≤ %sp)…", video_id, h)
    info = extract(cfg, row["url"], opts, download=True)
    path = find_downloaded(cfg, video_id)
    if not path:
        raise RuntimeError("Vidéo trop lourde pour la place libre du serveur" if budget < 4e9
                           else "yt-dlp n'a produit aucun fichier vidéo")
    meta = {k: info.get(k) for k in META_FIELDS}
    db.update_video(
        video_id, status="telechargee", file_path=str(path), error=None, meta=meta,
        title=info.get("title"), channel=info.get("channel"),
        duration=info.get("duration"), upload_date=info.get("upload_date"),
    )
    if not row["poster"]:
        make_poster(cfg, db, video_id, path, info.get("duration"))
    log.info("[%s] Téléchargée : %s (%.0f min)", video_id, path.name, (info.get("duration") or 0) / 60)
    return path


def probe_duration(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "default=nw=1:nk=1", str(path)], capture_output=True, text=True)
    try:
        return float(out.stdout.strip())
    except ValueError:
        raise RuntimeError("Fichier vidéo illisible (ffprobe)")


def make_poster(cfg: Config, db: DB, video_id: str, path: Path, duration: float | None) -> None:
    """Image d'aperçu de la vidéo pour l'accueil (prise vers 10 % de la durée). Sans effet si ça échoue."""
    out = cfg.subdir("frames") / f"{video_id}_poster.jpg"
    at = min(30.0, max(0.0, (duration or 0) * 0.1))
    try:
        proc = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{at:.2f}", "-i", str(path),
                               "-frames:v", "1", "-vf", "scale=480:-2", "-q:v", "4", str(out)],
                              capture_output=True, text=True, timeout=60)
        if proc.returncode == 0 and out.exists():
            db.update_video(video_id, poster=out.name)
    except Exception as exc:  # noqa: BLE001
        log.warning("[%s] Aperçu non créé : %s", video_id, exc)


def register_file(cfg: Config, db: DB, path: Path, original_name: str,
                  credit: dict | None = None, attach_to: str | None = None,
                  user=None, fmt: str = "horizontal") -> str:
    """Ajoute une vidéo envoyée directement (sans télécharger depuis YouTube). Renvoie son identifiant.

    credit : {"name", "channel_url"} quand on clippe un autre créateur avec son autorisation.
    attach_to : identifiant d'une vidéo déjà connue (détectée sur la chaîne surveillée) qui
    attendait son fichier ; elle garde alors son identifiant et son lien YouTube.
    """
    duration = probe_duration(path)
    # Fichier envoyé : au moins 1 min, et au moins deux fois la durée minimale d'un clip du format.
    min_s = max(60.0, 2 * float(cfg.for_format(fmt).get("clips.min_duration_s", 30) or 30))
    if duration and not attach_to and duration < min_s:
        raise ValueError(f"Vidéo trop courte ({int(duration)} s) : il faut au moins {fmt_duration(min_s)} "
                         "de vidéo où quelqu'un parle pour en tirer des clips")
    if user is not None and not user["is_admin"] and not attach_to:
        from . import accounts
        accounts.check_room(cfg, db, user, duration)
    existing = db.video(attach_to) if attach_to else None
    if attach_to and not existing:
        raise ValueError("Vidéo inconnue")
    video_id = attach_to or "f" + secrets.token_hex(5)  # 11 caractères, préfixe f = fichier
    final = cfg.subdir("videos") / f"{video_id}{path.suffix.lower() or '.mp4'}"
    path.replace(final)
    if existing:
        title = existing["title"] or video_id
    else:
        title = Path(original_name).stem.replace("_", " ").strip() or video_id
        db.add_video(video_id, f"fichier:{original_name}", None, title, duration,
                     user_id=user["id"] if user is not None else None, fmt=fmt)
    meta = {"title": title, "channel": (credit or {}).get("name", ""), "duration": duration, "chapters": []}
    if credit:
        meta["credit"] = credit
    db.update_video(video_id, status="telechargee", file_path=str(final), error=None, attempts=0,
                    duration=duration, meta=meta)
    make_poster(cfg, db, video_id, final, duration)
    log.info("[%s] Fichier reçu : %s (%.0f min)", video_id, original_name, duration / 60)
    return video_id


# --- Import par lien de partage (Google Drive, Dropbox, lien direct) -----------------

_DRIVE_ID = re.compile(r"(?:/file/d/|[?&]id=)([\w-]{20,})")


def direct_link(url: str) -> str:
    """Transforme un lien de partage en lien de téléchargement direct."""
    url = url.strip()
    if "drive.google.com" in url or "drive.usercontent.google.com" in url:
        m = _DRIVE_ID.search(url)
        if not m:
            raise ValueError("Lien Google Drive non reconnu : utilisez « Partager → Copier le lien »")
        # confirm=t : saute la page « fichier trop gros pour l'analyse antivirus ».
        return f"https://drive.usercontent.google.com/download?id={m.group(1)}&export=download&confirm=t"
    if "dropbox.com" in url:
        url = re.sub(r"([?&])dl=0", r"\1dl=1", url)
        return url if "dl=1" in url else url + ("&" if "?" in url else "?") + "dl=1"
    if "youtube.com" in url or "youtu.be" in url:
        raise ValueError("Les liens YouTube ne passent pas ici : demandez au créateur un lien Google Drive ou Dropbox")
    return url


def is_share_link(url: str) -> bool:
    return any(h in url for h in ("drive.google.com", "drive.usercontent.google.com", "dropbox.com"))


def import_link(cfg: Config, db: DB, url: str, credit: dict | None = None,
                user=None, fmt: str = "horizontal") -> str:
    """Télécharge une vidéo depuis un lien de partage puis l'enregistre comme un fichier envoyé."""
    import httpx

    src = direct_link(url)
    max_bytes = float(cfg.get("storage.max_upload_gb", 8)) * 1e9
    tmp = cfg.subdir("uploads") / f"lien-{secrets.token_hex(4)}.part"
    name = "video.mp4"
    log.info("Téléchargement du lien partagé…")
    try:
        with httpx.stream("GET", src, follow_redirects=True, timeout=httpx.Timeout(60, read=300)) as r:
            r.raise_for_status()
            ctype = r.headers.get("content-type", "")
            if ctype.startswith("text/html"):
                raise ValueError("Ce lien n'est pas public ou ne mène pas à un fichier vidéo : "
                                 "dans Drive/Dropbox, choisissez « Tous les utilisateurs disposant du lien »")
            m = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)', r.headers.get("content-disposition", ""))
            if m:
                from urllib.parse import unquote
                name = unquote(m.group(1))
            size = 0
            with tmp.open("wb") as fh:
                for chunk in r.iter_bytes(1 << 20):
                    size += len(chunk)
                    if size > max_bytes:
                        raise ValueError("Fichier trop volumineux")
                    fh.write(chunk)
        suffix = Path(name).suffix.lower() or ".mp4"
        video = tmp.with_suffix(suffix)
        tmp.replace(video)
        return register_file(cfg, db, video, name, credit=credit, user=user, fmt=fmt)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
