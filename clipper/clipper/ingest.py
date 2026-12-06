"""Ingestion : expansion d'URL (vidéo / playlist / chaîne) et téléchargement via yt-dlp."""

from __future__ import annotations

import os
import re
import secrets
import subprocess
from pathlib import Path
from typing import Any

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


def _ydl(cfg: Config, extra: dict[str, Any]):
    import yt_dlp  # import tardif : yt-dlp est lent à charger

    opts: dict[str, Any] = {"quiet": True, "no_warnings": True, "noprogress": True,
                            "logger": _YdlLogger()}
    # Si YouTube demande une connexion (« confirm you're not a bot ») :
    browser = cfg.get("ingest.cookies_from_browser")
    if browser:
        opts["cookiesfrombrowser"] = (browser,)  # cookies du navigateur local
    cookies = cfg.data_dir / "cookies.txt"
    if cookies.exists():
        opts["cookiefile"] = str(cookies)        # fichier cookies.txt déposé via la page Réglages
    proxy = cfg.get("ingest.proxy") or os.environ.get("CLIPPER_PROXY")
    if proxy:
        opts["proxy"] = proxy                    # serveur : passer par un proxy résidentiel
    opts.update(extra)
    return yt_dlp.YoutubeDL(opts)


BLOCKED_MSG = ("YouTube bloque le téléchargement depuis le serveur (« confirmez que vous n'êtes pas un robot »). "
               "Solution simple : téléchargez la vidéo depuis YouTube Studio puis utilisez le bouton "
               "« Envoyer un fichier vidéo ». Autres solutions : page Réglages → « Si YouTube bloque ».")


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
    try:
        with _ydl(cfg, {"extract_flat": "in_playlist", "skip_download": True}) as ydl:
            info = ydl.extract_info(norm, download=False)
    except Exception as exc:  # noqa: BLE001
        raise _friendly(exc) from exc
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


def add_url(cfg: Config, db: DB, url: str) -> tuple[int, int, int]:
    """Enregistre une URL. Renvoie (ajoutées, doublons, ignorées car trop courtes)."""
    kind, videos = expand(cfg, url)
    db.add_source(url, kind)
    min_duration = float(cfg.get("ingest.min_duration_s", 0) or 0)
    added = dupes = short = 0
    for v in videos:
        if v["duration"] and v["duration"] < min_duration:
            short += 1
            log.debug("Ignorée (trop courte, %ss) : %s", v["duration"], v["title"])
            continue
        if db.add_video(v["id"], v["url"], url, v["title"], v["duration"]):
            added += 1
            log.info("Ajoutée : %s — %s", v["id"], v["title"] or "?")
        else:
            dupes += 1
            log.info("Déjà connue, ignorée : %s", v["id"])
    return added, dupes, short


def find_downloaded(cfg: Config, video_id: str) -> Path | None:
    """Fichier vidéo complet déjà présent (les .part de yt-dlp ne comptent pas)."""
    for p in cfg.subdir("videos").glob(f"{video_id}.*"):
        if p.suffix in (".mkv", ".mp4", ".webm"):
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

    h = int(cfg.get("ingest.max_height", 1080))
    opts = {
        # Meilleure vidéo jusqu'à max_height + meilleur audio, fusionnés sans réencodage.
        "format": f"bv*[height<={h}]+ba/b[height<={h}]/bv*+ba/b",
        "merge_output_format": "mkv",
        "outtmpl": str(cfg.subdir("videos") / "%(id)s.%(ext)s"),
        "retries": 10,
        "fragment_retries": 10,
        "continuedl": True,  # reprise d'un téléchargement interrompu
    }
    log.info("[%s] Téléchargement (≤ %sp)…", video_id, h)
    try:
        with _ydl(cfg, opts) as ydl:
            info = ydl.extract_info(row["url"], download=True)
    except Exception as exc:  # noqa: BLE001
        raise _friendly(exc) from exc
    path = find_downloaded(cfg, video_id)
    if not path:
        raise RuntimeError("yt-dlp n'a produit aucun fichier vidéo")
    meta = {k: info.get(k) for k in META_FIELDS}
    db.update_video(
        video_id, status="telechargee", file_path=str(path), error=None, meta=meta,
        title=info.get("title"), channel=info.get("channel"),
        duration=info.get("duration"), upload_date=info.get("upload_date"),
    )
    log.info("[%s] Téléchargée : %s (%.0f min)", video_id, path.name, (info.get("duration") or 0) / 60)
    return path


def probe_duration(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "default=nw=1:nk=1", str(path)], capture_output=True, text=True)
    try:
        return float(out.stdout.strip())
    except ValueError:
        raise RuntimeError("Fichier vidéo illisible (ffprobe)")


def register_file(cfg: Config, db: DB, path: Path, original_name: str) -> str:
    """Ajoute une vidéo envoyée directement (sans YouTube). Renvoie son identifiant."""
    duration = probe_duration(path)
    video_id = "f" + secrets.token_hex(5)  # 11 caractères, comme un ID YouTube, préfixe f = fichier
    final = cfg.subdir("videos") / f"{video_id}{path.suffix.lower() or '.mp4'}"
    path.replace(final)
    title = Path(original_name).stem.replace("_", " ").strip() or video_id
    db.add_video(video_id, f"fichier:{original_name}", None, title, duration)
    db.update_video(video_id, status="telechargee", file_path=str(final),
                    meta={"title": title, "channel": "", "duration": duration, "chapters": []})
    log.info("[%s] Fichier reçu : %s (%.0f min)", video_id, original_name, duration / 60)
    return video_id
