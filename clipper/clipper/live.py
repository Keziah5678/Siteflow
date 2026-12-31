"""Lives TikTok (et autres directs lisibles par yt-dlp) : Clipper enregistre le direct, puis crée les clips.

On colle le lien du live (https://www.tiktok.com/@pseudo/live). yt-dlp donne l'adresse du flux,
ffmpeg l'enregistre sans réencodage dans un .ts (lisible même si le serveur redémarre en plein
enregistrement) jusqu'à la fin du live, au bouton « Arrêter », ou à la durée maximale. Le fichier est
alors remis en .mp4 et la vidéo passe au statut « telechargee » : le pipeline habituel prend la suite.
"""
from __future__ import annotations

import re
import secrets
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .config import Config
from .db import DB
from .log import get_logger

log = get_logger("live")

STATUS = "enregistrement"
_LIVE_RE = re.compile(r"tiktok\.com/@[^/?#]+/live", re.I)
_running: dict[str, subprocess.Popen] = {}
_stopped: set[str] = set()
_lock = threading.Lock()


def is_live_url(url: str) -> bool:
    return bool(_LIVE_RE.search(url or ""))


def max_seconds(cfg: Config, db: DB, user) -> int:
    """Durée d'enregistrement maximale : réglage `live.max_minutes`, et pour un client ce qu'il reste du forfait."""
    from . import accounts

    cap = int(float(cfg.get("live.max_minutes", 180) or 180) * 60)
    if user is not None and not user["is_admin"]:
        left = accounts.limit_seconds(cfg, user) - accounts.used_seconds(db, user["id"])
        cap = min(cap, int(max(0.0, left)))
    return cap


def stream_info(cfg: Config, url: str) -> dict[str, Any]:
    """Lit le live (sans rien télécharger). ValueError claire si le compte n'est pas en direct."""
    from . import ingest

    opts = {"skip_download": True, "format": "best"}
    try:
        try:
            info = ingest.extract(cfg, url, opts, download=False)
        except Exception:  # noqa: BLE001
            # TikTok répond parfois « pas en live » à un serveur bloqué : on revérifie par le proxy s'il y en a un.
            if not ingest.proxy_url(cfg):
                raise
            with ingest._ydl(cfg, opts, use_proxy=True) as ydl:
                info = ydl.extract_info(url, download=False)
    except Exception as exc:  # noqa: BLE001
        text = str(exc).lower()
        if "not currently live" in text or "is offline" in text or "not live" in text:
            raise ValueError("Ce compte n'est pas en live en ce moment. Collez le lien pendant le direct.") from exc
        raise ValueError(f"Live illisible : {exc}") from exc
    if info.get("is_live") is False:
        raise ValueError("Ce compte n'est pas en live en ce moment. Collez le lien pendant le direct.")
    stream = info.get("url")
    if not stream:
        fmts = [f for f in (info.get("formats") or []) if f.get("url")]
        if fmts:
            stream = fmts[-1]["url"]
            info.setdefault("http_headers", fmts[-1].get("http_headers"))
    if not stream:
        raise ValueError("Impossible de trouver le flux de ce live")
    return {"stream": stream, "headers": info.get("http_headers") or {},
            "title": info.get("title") or info.get("description") or "Live TikTok",
            "channel": info.get("uploader") or info.get("channel") or "",
            "id": str(info.get("id") or "")}


def _ts_path(cfg: Config, video_id: str) -> Path:
    return cfg.subdir("videos") / f"{video_id}.ts"


def start(cfg: Config, db: DB, url: str, user=None, fmt: str = "vertical",
          on_done: Callable[[str], None] | None = None) -> str:
    """Démarre l'enregistrement d'un live dans un fil à part. Renvoie l'identifiant de la vidéo."""
    from . import accounts

    if user is not None and not user["is_admin"]:
        accounts.check_room(cfg, db, user, 60)
    limit = max_seconds(cfg, db, user)
    if limit < 60:
        raise ValueError("Forfait du mois presque épuisé : pas assez de temps pour enregistrer un live.")
    info = stream_info(cfg, url)
    video_id = accounts.video_prefix(user) + "live-" + secrets.token_hex(4)
    title = f"Live de {info['channel']}" if info["channel"] else info["title"]
    db.add_video(video_id, url, url, title, None, user_id=user["id"] if user is not None else None, fmt=fmt)
    db.update_video(video_id, status=STATUS, meta={"title": title, "channel": info["channel"], "live": True,
                                                    "max_s": limit, "started": time.time()})
    from . import ingest
    proxy = ingest.proxy_url(cfg) if info["stream"].startswith("http") else ""
    always = proxy and cfg.get("ingest.proxy_mode", "secours") == "toujours"
    ts = _ts_path(cfg, video_id)

    def launch(via_proxy: bool) -> subprocess.Popen:
        proc = subprocess.Popen(_command(info, ts, limit, proxy if via_proxy else ""), stdin=subprocess.PIPE,
                                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        with _lock:
            _running[video_id] = proc
        return proc

    proc = launch(bool(always))
    log.info("[%s] Enregistrement du live : %s (%d min max)", video_id, url, limit // 60)

    def wait() -> None:
        nonlocal proc
        began = time.time()
        _, err = proc.communicate()
        # La plateforme refuse le flux au serveur (rien d'enregistré, échec immédiat) : on recommence par le proxy.
        if video_id not in _stopped and proxy and not always and time.time() - began < 60 and (not ts.exists() or ts.stat().st_size < 10_000):
            log.info("[%s] Flux refusé sans proxy, nouvel essai par le proxy", video_id)
            proc = launch(True)
            _, err = proc.communicate()
        with _lock:
            _running.pop(video_id, None)
        d = DB(cfg.db_path)
        try:
            finish(cfg, d, video_id)
            if on_done:
                on_done(video_id)  # lance la création des clips de CE live
        except Exception as exc:  # noqa: BLE001
            detail = (err or b"").decode(errors="replace").strip()[-300:]
            log.error("[%s] Live non enregistré : %s %s", video_id, exc, detail)
            d.update_video(video_id, error=f"Live non enregistré : {exc}")

    threading.Thread(target=wait, name=f"live-{video_id}", daemon=True).start()
    return video_id


def _command(info: dict[str, Any], ts: Path, limit: int, proxy: str = "") -> list[str]:
    """Commande ffmpeg qui enregistre le flux tel quel (sans réencodage) dans un .ts."""
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
    headers = info.get("headers") or {}
    if info["stream"].startswith("http"):
        if headers.get("User-Agent"):
            cmd += ["-user_agent", headers["User-Agent"]]
        extra = "".join(f"{k}: {v}\r\n" for k, v in headers.items() if k.lower() not in ("user-agent", "accept-encoding"))
        if extra:
            cmd += ["-headers", extra]
        if proxy:
            cmd += ["-http_proxy", proxy]
        # Fin du direct sans fermeture propre de la connexion : 30 s sans données = live terminé.
        cmd += ["-rw_timeout", "30000000"]
    return cmd + ["-i", info["stream"], "-t", str(limit), "-map", "0:v:0?", "-map", "0:a:0?", "-c", "copy",
                  "-f", "mpegts", str(ts)]


def stop(video_id: str) -> bool:
    """Arrête proprement l'enregistrement (« q » à ffmpeg). Le fichier est gardé et traité."""
    with _lock:
        proc = _running.get(video_id)
    if not proc or proc.poll() is not None:
        return False
    _stopped.add(video_id)
    try:
        proc.stdin.write(b"q")
        proc.stdin.flush()
    except (BrokenPipeError, OSError):
        proc.terminate()
    return True


def is_recording(video_id: str) -> bool:
    with _lock:
        proc = _running.get(video_id)
    return bool(proc and proc.poll() is None)


def finish(cfg: Config, db: DB, video_id: str) -> Path:
    """Remet l'enregistrement en .mp4 et passe la vidéo au pipeline (statut « telechargee »)."""
    from . import ingest

    ts = _ts_path(cfg, video_id)
    if not ts.exists() or ts.stat().st_size < 10_000:
        ts.unlink(missing_ok=True)
        raise RuntimeError("le live n'a rien donné (fin du direct, ou flux refusé par la plateforme)")
    out = cfg.subdir("videos") / f"{video_id}.mp4"
    proc = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(ts),
                           "-c", "copy", "-movflags", "+faststart", str(out)], capture_output=True, text=True)
    if proc.returncode != 0:
        out.unlink(missing_ok=True)
        raise RuntimeError(proc.stderr.strip()[-300:] or "remise en .mp4 impossible")
    ts.unlink(missing_ok=True)
    duration = ingest.probe_duration(out)
    row = db.video(video_id)
    import json
    meta = json.loads(row["meta_json"] or "{}") if row and row["meta_json"] else {}
    meta.update({"duration": duration, "chapters": []})
    try:  # un live a souvent des images par seconde variables : la découpe les rendra constantes
        meta["media"] = ingest.inspect(out)
    except (ingest.MediaError, OSError, subprocess.SubprocessError) as exc:
        log.warning("[%s] Contrôle du live : %s", video_id, exc)
    db.update_video(video_id, status="telechargee", file_path=str(out), duration=duration, error=None,
                    attempts=0, meta=meta)
    ingest.make_poster(cfg, db, video_id, out, duration)
    log.info("[%s] Live enregistré : %.0f min", video_id, duration / 60)
    return out


def recover(cfg: Config, db: DB) -> int:
    """Au démarrage : un live coupé par un redémarrage du serveur est terminé avec ce qui a été enregistré."""
    done = 0
    for v in db.videos([STATUS]):
        if is_recording(v["id"]):
            continue
        try:
            finish(cfg, db, v["id"])
            done += 1
        except Exception as exc:  # noqa: BLE001
            db.update_video(v["id"], error=f"Live interrompu : {exc}")
    return done
