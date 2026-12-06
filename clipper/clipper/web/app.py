"""Interface web locale : ajout d'URL, traitement, revue des clips, publication, statistiques.

Tout est enregistré dans SQLite au fil des clics. Les travaux longs (téléchargement,
découpe, upload) passent par la file de tâches de fond.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .. import cut, ingest, pipeline, publish, quota, stats, thumbs
from ..bounds import fmt_duration
from ..config import Config
from ..db import DB, now
from ..transcript import fmt_ts
from .jobs import JobRunner

HERE = Path(__file__).resolve().parent

STATUS_LABELS = {
    "ajoutee": "En attente", "telechargee": "Téléchargée", "transcrite": "Transcrite",
    "selectionnee": "Clips choisis", "bornee": "Bornes calées", "titree": "Titres écrits",
    "decoupee": "Clips découpés", "en_revue": "À revoir",
}
CLIP_LABELS = {"candidat": "À décider", "valide": "Validé · en file", "rejete": "Rejeté",
               "hors_duree": "Rejet auto", "upload_en_cours": "Envoi en cours", "programme": "Programmé"}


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


def create_app(cfg: Config) -> FastAPI:
    app = FastAPI(title="Clipper", docs_url=None, redoc_url=None)
    runner = JobRunner(cfg)
    runner.start()
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    tz = ZoneInfo(cfg.get("publish.timezone", "Europe/Paris"))

    def local_dt(iso: str | None) -> str:
        if not iso:
            return ""
        return datetime.fromisoformat(iso).astimezone(tz).strftime("%d/%m/%Y %H:%M")

    templates.env.filters.update(ts=fmt_ts, dur=fmt_duration, local_dt=local_dt)
    templates.env.globals.update(STATUS_LABELS=STATUS_LABELS, CLIP_LABELS=CLIP_LABELS)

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
            "topic": c["topic"], "score": c["score"], "reason": c["reason"],
            "reject_reason": c["reject_reason"],
            "titles": json.loads(c["titles_json"] or "[]"), "title": c["title"] or "",
            "description": c["description"] or "", "tags": json.loads(c["tags_json"] or "[]"),
            "thumb_text": c["thumb_text"] or "",
            "clip_url": media(c["clip_path"], "clips"), "thumb_url": media(c["thumb_path"], "thumbs"),
            "frames": [{"url": media(f["path"], "frames"), "face": f["face"] > 0} for f in frames],
            "thumb_frame": c["thumb_frame"],
            "recut_pending": bool(c["clip_path"]) and c["cut_sig"] != cut.signature(c["start"], c["end"]),
            "busy": runner.busy_with(f"recut:{c['id']}"),
            "youtube_id": c["youtube_id"], "publish_at": local_dt(c["publish_at"]),
        }

    # --- Pages --------------------------------------------------------------------
    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        d = db()
        costs = d.cost_by_video()
        videos = []
        for v in d.videos():
            clips = d.clips(v["id"])
            videos.append({
                "id": v["id"], "title": v["title"] or v["url"], "status": v["status"],
                "error": v["error"], "duration": v["duration"] or 0, "cost": costs.get(v["id"], 0),
                "n_candidates": sum(c["status"] == "candidat" for c in clips),
                "n_valid": sum(c["status"] in ("valide", "upload_en_cours", "programme") for c in clips),
                "n_total": sum(c["status"] != "hors_duree" for c in clips),
            })
        queue = [clip_dict(c) for c in publish.queue(d)]
        scheduled = [clip_dict(c) for c in d.conn.execute(
            "SELECT * FROM clips WHERE status IN ('programme','upload_en_cours') ORDER BY publish_at DESC LIMIT 30")]
        return templates.TemplateResponse(request, "index.html", {
            "videos": videos, "queue": queue, "scheduled": scheduled,
            "total_cost": d.total_cost(), "quota_left": quota.remaining(cfg, d),
            "quota_max": quota.daily_limit(cfg), "uploads_left": quota.uploads_left(cfg, d),
            "quota_per_clip": quota.cost_per_clip(cfg),
            "stats": d.all_stats(),
        })

    @app.get("/video/{video_id}", response_class=HTMLResponse)
    def video_page(request: Request, video_id: str):
        d = db()
        v = d.video(video_id)
        if not v:
            raise HTTPException(404, "Vidéo inconnue")
        clips = [clip_dict(c) for c in d.clips(video_id)]
        main = [c for c in clips if c["status"] != "hors_duree"]
        rejected = [c for c in clips if c["status"] == "hors_duree"]
        return templates.TemplateResponse(request, "video.html", {
            "video": v, "clips": main, "rejected": rejected, "cost": d.cost_by_video().get(video_id, 0),
            "limits": {"min": cfg.get("clips.min_duration_s", 120), "max": cfg.get("clips.max_duration_s", 300)},
        })

    # --- API : traitement ----------------------------------------------------------
    def run_pipeline(c: Config, d: DB) -> None:
        pipeline.run(c, d)

    @app.post("/api/add")
    async def api_add(request: Request):
        url = (await request.json()).get("url", "").strip()
        if not url.startswith("http"):
            raise HTTPException(400, "Collez une URL YouTube complète (https://…)")

        def job(c: Config, d: DB) -> None:
            added, dupes, short = ingest.add_url(c, d, url)
            from ..log import get_logger
            get_logger("web").info("%d vidéo(s) ajoutée(s), %d déjà connue(s), %d trop courte(s)",
                                   added, dupes, short)
        runner.submit(f"add:{url}", "Lecture de l'URL", job)
        runner.submit("pipeline", "Traitement des vidéos", run_pipeline)
        return {"ok": True}

    @app.post("/api/run")
    def api_run():
        runner.submit("pipeline", "Traitement des vidéos", run_pipeline)
        return {"ok": True}

    @app.post("/api/video/{video_id}/retry")
    def api_retry(video_id: str):
        db().update_video(video_id, attempts=0, error=None)
        runner.submit("pipeline", "Traitement des vidéos", run_pipeline)
        return {"ok": True}

    @app.get("/api/state")
    def api_state():
        d = db()
        return {**runner.state(), "videos": {v["id"]: v["status"] for v in d.videos()},
                "quota_left": quota.remaining(cfg, d)}

    # --- API : clips ---------------------------------------------------------------
    def get_clip(d: DB, clip_id: int):
        c = d.clip(clip_id)
        if not c:
            raise HTTPException(404, "Clip inconnu")
        return c

    @app.get("/api/clip/{clip_id}")
    def api_clip(clip_id: int):
        return clip_dict(get_clip(db(), clip_id))

    @app.post("/api/clip/{clip_id}/decision")
    async def api_decision(clip_id: int, request: Request):
        d = db()
        c = get_clip(d, clip_id)
        decision = (await request.json()).get("decision")
        if c["status"] in ("programme", "upload_en_cours"):
            raise HTTPException(409, "Ce clip est déjà envoyé sur YouTube")
        if decision == "valide":
            if c["cut_sig"] != cut.signature(c["start"], c["end"]):
                raise HTTPException(409, "Attendez la fin de la re-découpe avant de valider")
            if not (c["title"] or "").strip():
                raise HTTPException(400, "Le clip n'a pas de titre")
            d.update_clip(clip_id, status="valide", queued_at=now())
        elif decision in ("rejete", "candidat"):
            d.update_clip(clip_id, status=decision, queued_at=None)
        else:
            raise HTTPException(400, "Décision inconnue")
        return clip_dict(d.clip(clip_id))

    @app.post("/api/clip/{clip_id}/fields")
    async def api_fields(clip_id: int, request: Request):
        d = db()
        c = get_clip(d, clip_id)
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
        get_clip(d, clip_id)
        idx = int((await request.json()).get("index", 0))
        d.update_clip(clip_id, thumb_frame=idx)
        thumbs.render_thumb(cfg, d, clip_id)
        return clip_dict(d.clip(clip_id))

    @app.post("/api/clip/{clip_id}/adjust")
    async def api_adjust(clip_id: int, request: Request):
        d = db()
        c = get_clip(d, clip_id)
        if c["status"] in ("programme", "upload_en_cours"):
            raise HTTPException(409, "Ce clip est déjà envoyé sur YouTube")
        body = await request.json()
        which, delta = body.get("which"), float(body.get("delta", 0))
        start, end = c["start"], c["end"]
        if which == "start":
            start = max(0.0, start + delta)
        elif which == "end":
            end = min(d.video(c["video_id"])["duration"] or end + delta, end + delta)
        else:
            raise HTTPException(400, "Borne inconnue")
        min_s, max_s = cfg.get("clips.min_duration_s", 120), cfg.get("clips.max_duration_s", 300)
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
            cut.cut_one(cf, dd, clip_id)
            thumbs.render_thumb(cf, dd, clip_id)
        runner.submit(f"recut:{clip_id}", f"Re-découpe du clip {clip_id}", job)
        return clip_dict(d.clip(clip_id))

    # --- Réglages : clés et connexion YouTube (écrits dans .env, jamais affichés) ---
    env_path = cfg.root / ".env"
    secret_names = ["DEEPGRAM_API_KEY", "ANTHROPIC_API_KEY"]

    def youtube_secret_path() -> Path:
        p = Path(os.environ.get("YOUTUBE_CLIENT_SECRET_FILE", "client_secret.json"))
        return p if p.is_absolute() else cfg.root / p

    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request):
        keys = {n: bool(os.environ.get(n, "").strip()) for n in secret_names}
        return templates.TemplateResponse(request, "settings.html", {
            "keys": keys, "youtube_secret": youtube_secret_path().exists(),
            "youtube_connected": (cfg.data_dir / "youtube_token.json").exists(),
            "ant_login": shutil.which("ant") is not None,
        })

    @app.post("/api/settings/key")
    async def api_set_key(request: Request):
        body = await request.json()
        name, value = body.get("name"), str(body.get("value", "")).strip()
        if name not in secret_names:
            raise HTTPException(400, "Clé inconnue")
        if not value or any(c.isspace() for c in value):
            raise HTTPException(400, "Clé vide ou invalide (pas d'espaces)")
        set_env_value(env_path, name, value)
        os.environ[name] = value
        return {"ok": True}

    @app.post("/api/settings/youtube-secret")
    async def api_youtube_secret(request: Request):
        text = (await request.json()).get("content", "")
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            raise HTTPException(400, "Ce fichier n'est pas un JSON valide")
        if "installed" not in data:
            raise HTTPException(400, "Fichier inattendu : créez un identifiant OAuth de type « Application de bureau »")
        youtube_secret_path().write_text(json.dumps(data), encoding="utf-8")
        return {"ok": True}

    @app.post("/api/settings/youtube-connect")
    def api_youtube_connect():
        from ..youtube import YouTube

        def job(c: Config, d: DB) -> None:
            YouTube(c)  # ouvre le navigateur pour l'autorisation si besoin
            from ..log import get_logger
            get_logger("web").info("Chaîne YouTube connectée")
        runner.submit("youtube-connect", "Connexion à YouTube", job)
        return {"ok": True}

    # --- API : publication et statistiques -----------------------------------------
    @app.post("/api/publish")
    def api_publish():
        runner.submit("publish", "Publication YouTube", lambda c, d: publish.publish(c, d))
        return {"ok": True}

    @app.post("/api/stats")
    def api_stats():
        def job(c: Config, d: DB) -> None:
            stats.update(c, d)
            stats.export_csv(d, c.data_dir / "stats.csv")
        runner.submit("stats", "Relevé des statistiques", job)
        return {"ok": True}

    @app.get("/stats.csv")
    def stats_csv():
        path = stats.export_csv(db(), cfg.data_dir / "stats.csv")
        return FileResponse(path, filename=f"clipper-stats-{datetime.now(timezone.utc):%Y%m%d}.csv",
                            media_type="text/csv")

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)

    return app
