"""Accès à YouTube (Data API v3 + Analytics API v2) avec OAuth.

Le premier appel ouvre le navigateur pour autoriser Clipper sur votre chaîne ; le jeton est
ensuite gardé dans data/youtube_token.json et rafraîchi automatiquement.
Toute la surface utilisée par Clipper est dans la classe YouTube : les tests la remplacent
par une fausse implémentation.
"""

from __future__ import annotations

import os
from pathlib import Path

from .config import Config, ConfigError
from .log import get_logger

log = get_logger("youtube")

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
]
QUOTA_REASONS = {"quotaExceeded", "dailyLimitExceeded", "uploadLimitExceeded"}


class QuotaExceeded(Exception):
    """YouTube refuse : quota du jour (ou limite d'uploads) atteint."""


def _credentials(cfg: Config):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow

    token_path = cfg.data_dir / "youtube_token.json"
    creds = None
    if token_path.exists():
        creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)
    if creds and creds.valid:
        return creds
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
    else:
        secret = Path(os.environ.get("YOUTUBE_CLIENT_SECRET_FILE", "client_secret.json"))
        if not secret.is_absolute():
            secret = cfg.root / secret
        if not secret.exists():
            raise ConfigError(f"Fichier OAuth YouTube introuvable : {secret} (voir README, section YouTube)")
        log.info("Ouverture du navigateur pour autoriser l'accès à votre chaîne YouTube…")
        flow = InstalledAppFlow.from_client_secrets_file(str(secret), SCOPES)
        creds = flow.run_local_server(port=0, prompt="consent")
    token_path.write_text(creds.to_json(), encoding="utf-8")
    return creds


def _reason(exc) -> str:
    try:
        return exc.error_details[0].get("reason", "")  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        return ""


class YouTube:
    def __init__(self, cfg: Config):
        from googleapiclient.discovery import build

        creds = _credentials(cfg)
        self.api = build("youtube", "v3", credentials=creds, cache_discovery=False)
        self.analytics = build("youtubeAnalytics", "v2", credentials=creds, cache_discovery=False)

    def _run(self, request):
        from googleapiclient.errors import HttpError

        try:
            return request.execute()
        except HttpError as exc:
            if _reason(exc) in QUOTA_REASONS:
                raise QuotaExceeded(_reason(exc)) from exc
            raise

    def upload(self, body: dict, path: Path) -> str:
        from googleapiclient.errors import HttpError
        from googleapiclient.http import MediaFileUpload

        media = MediaFileUpload(str(path), mimetype="video/mp4", chunksize=8 * 1024 * 1024, resumable=True)
        request = self.api.videos().insert(part="snippet,status", body=body, media_body=media)
        response = None
        try:
            while response is None:
                status, response = request.next_chunk(num_retries=5)
                if status:
                    log.debug("Upload : %d %%", int(status.progress() * 100))
        except HttpError as exc:
            if _reason(exc) in QUOTA_REASONS:
                raise QuotaExceeded(_reason(exc)) from exc
            raise
        return response["id"]

    def set_thumbnail(self, video_id: str, path: Path) -> None:
        from googleapiclient.http import MediaFileUpload

        self._run(self.api.thumbnails().set(videoId=video_id,
                                            media_body=MediaFileUpload(str(path), mimetype="image/jpeg")))

    def add_to_playlist(self, playlist_id: str, video_id: str) -> None:
        self._run(self.api.playlistItems().insert(part="snippet", body={"snippet": {
            "playlistId": playlist_id, "resourceId": {"kind": "youtube#video", "videoId": video_id}}}))

    def recent_uploads(self) -> list[dict]:
        """50 derniers uploads de la chaîne : [{id, title}] (2 unités de quota)."""
        ch = self._run(self.api.channels().list(part="contentDetails", mine=True))
        uploads = ch["items"][0]["contentDetails"]["relatedPlaylists"]["uploads"]
        items = self._run(self.api.playlistItems().list(part="snippet", playlistId=uploads, maxResults=50))
        return [{"id": i["snippet"]["resourceId"]["videoId"], "title": i["snippet"]["title"]}
                for i in items.get("items", [])]

    def views(self, video_ids: list[str]) -> dict[str, int]:
        """Vues actuelles (temps réel), 1 unité par lot de 50."""
        out: dict[str, int] = {}
        for i in range(0, len(video_ids), 50):
            res = self._run(self.api.videos().list(part="statistics", id=",".join(video_ids[i:i + 50])))
            for item in res.get("items", []):
                out[item["id"]] = int(item["statistics"].get("viewCount", 0))
        return out

    def analytics_report(self, video_id: str, start: str, end: str) -> dict | None:
        """Vues, durée moyenne (s) et pourcentage moyen regardé entre deux dates (incluses).

        None si YouTube Analytics n'a pas encore de données (délai habituel : 2 à 3 jours).
        """
        res = self._run(self.analytics.reports().query(
            ids="channel==MINE", startDate=start, endDate=end, filters=f"video=={video_id}",
            metrics="views,averageViewDuration,averageViewPercentage"))
        rows = res.get("rows") or []
        if not rows:
            return None
        views, avg_s, avg_pct = rows[0]
        return {"views": int(views), "avg_view_s": float(avg_s), "avg_view_pct": float(avg_pct)}
