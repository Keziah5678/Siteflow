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


def client_secret_path(cfg: Config) -> Path:
    """Fichier OAuth Google : dans data/ en mode serveur (déposé via la page Réglages)."""
    if cfg.server_mode:
        return cfg.data_dir / "client_secret.json"
    secret = Path(os.environ.get("YOUTUBE_CLIENT_SECRET_FILE", "client_secret.json"))
    return secret if secret.is_absolute() else cfg.root / secret


def token_path(cfg: Config) -> Path:
    return cfg.data_dir / "youtube_token.json"


# --- Connexion par redirection web (mode serveur) ---------------------------------

def _web_flow(cfg: Config, redirect_uri: str, state: str | None = None):
    from google_auth_oauthlib.flow import Flow

    os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")  # Google peut renvoyer les scopes dans un autre ordre
    return Flow.from_client_secrets_file(str(client_secret_path(cfg)), scopes=SCOPES,
                                         redirect_uri=redirect_uri, state=state)


def start_web_auth(cfg: Config, redirect_uri: str) -> str:
    """Renvoie l'URL Google d'autorisation ; mémorise l'état pour le retour."""
    import json

    flow = _web_flow(cfg, redirect_uri)
    url, state = flow.authorization_url(access_type="offline", prompt="consent", include_granted_scopes="true")
    (cfg.data_dir / "oauth_state.json").write_text(json.dumps(
        {"state": state, "code_verifier": getattr(flow, "code_verifier", None)}), encoding="utf-8")
    return url


def finish_web_auth(cfg: Config, redirect_uri: str, authorization_response: str) -> None:
    """Échange le code reçu de Google contre un jeton, enregistré dans data/youtube_token.json."""
    import json

    saved_path = cfg.data_dir / "oauth_state.json"
    if not saved_path.exists():
        raise ConfigError("Connexion YouTube expirée : recommencez depuis la page Réglages")
    saved = json.loads(saved_path.read_text(encoding="utf-8"))
    flow = _web_flow(cfg, redirect_uri, state=saved["state"])
    if saved.get("code_verifier"):
        flow.code_verifier = saved["code_verifier"]
    flow.fetch_token(authorization_response=authorization_response)
    token_path(cfg).write_text(flow.credentials.to_json(), encoding="utf-8")
    saved_path.unlink(missing_ok=True)


def _credentials(cfg: Config):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow

    token_path_ = token_path(cfg)
    creds = None
    if token_path_.exists():
        creds = Credentials.from_authorized_user_file(str(token_path_), SCOPES)
    if creds and creds.valid:
        return creds
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
    elif cfg.server_mode:
        raise ConfigError("Chaîne YouTube non connectée : page Réglages → « Connecter ma chaîne »")
    else:
        secret = client_secret_path(cfg)
        if not secret.exists():
            raise ConfigError(f"Fichier OAuth YouTube introuvable : {secret} (voir README, section YouTube)")
        log.info("Ouverture du navigateur pour autoriser l'accès à votre chaîne YouTube…")
        flow = InstalledAppFlow.from_client_secrets_file(str(secret), SCOPES)
        creds = flow.run_local_server(port=0, prompt="consent")
    token_path_.write_text(creds.to_json(), encoding="utf-8")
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

    def channel_uploads(self, ref: str) -> list[dict]:
        """Dernières vidéos d'une chaîne publique (2 unités) : [{id, title, published_at}].

        ref : identifiant UC…, @pseudo, ou lien youtube.com/@pseudo ou /channel/UC….
        """
        import re as _re

        ref = ref.strip()
        m = _re.search(r"(UC[\w-]{22})", ref)
        if m:
            req = self.api.channels().list(part="contentDetails", id=m.group(1))
        else:
            h = _re.search(r"@([\w.\-]+)", ref)
            if not h:
                raise ValueError("Chaîne non reconnue : collez son lien (youtube.com/@nom) ou son @nom")
            req = self.api.channels().list(part="contentDetails", forHandle="@" + h.group(1))
        ch = self._run(req)
        if not ch.get("items"):
            raise ValueError(f"Chaîne introuvable : {ref}")
        uploads = ch["items"][0]["contentDetails"]["relatedPlaylists"]["uploads"]
        items = self._run(self.api.playlistItems().list(part="snippet,contentDetails",
                                                        playlistId=uploads, maxResults=10))
        return [{"id": i["contentDetails"]["videoId"], "title": i["snippet"]["title"],
                 "published_at": i["contentDetails"].get("videoPublishedAt") or i["snippet"].get("publishedAt")}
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
