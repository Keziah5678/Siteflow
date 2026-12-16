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


def token_path(cfg: Config, user_id: int | None = None) -> Path:
    """Jeton de la chaîne de l'administrateur, ou de celle d'un client Pro (data/youtube_tokens/<id>.json)."""
    if user_id is None:
        return cfg.data_dir / "youtube_token.json"
    folder = cfg.data_dir / "youtube_tokens"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{int(user_id)}.json"


def _state_path(cfg: Config, user_id: int | None) -> Path:
    return cfg.data_dir / ("oauth_state.json" if user_id is None else f"oauth_state_{int(user_id)}.json")


# --- Connexion par redirection web (mode serveur) ---------------------------------

def _web_flow(cfg: Config, redirect_uri: str, state: str | None = None):
    from google_auth_oauthlib.flow import Flow

    os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")  # Google peut renvoyer les scopes dans un autre ordre
    return Flow.from_client_secrets_file(str(client_secret_path(cfg)), scopes=SCOPES,
                                         redirect_uri=redirect_uri, state=state)


def start_web_auth(cfg: Config, redirect_uri: str, user_id: int | None = None, back: str = "") -> str:
    """Renvoie l'URL Google d'autorisation ; mémorise l'état pour le retour (propriétaire et adresse du
    site d'où part la connexion : le retour de Google peut arriver sur une autre adresse du même serveur)."""
    import json

    flow = _web_flow(cfg, redirect_uri)
    url, state = flow.authorization_url(access_type="offline", prompt="consent", include_granted_scopes="true")
    _state_path(cfg, user_id).write_text(json.dumps(
        {"state": state, "code_verifier": getattr(flow, "code_verifier", None), "owner": user_id,
         "back": back}), encoding="utf-8")
    return url


def find_state(cfg: Config, state: str) -> dict | None:
    """Connexion en cours dont l'état (secret aléatoire donné à Google) correspond : sert au retour de
    Google sur une adresse où la personne n'a pas de session (cookie propre à chaque domaine)."""
    import hmac
    import json

    if not state:
        return None
    for p in cfg.data_dir.glob("oauth_state*.json"):
        try:
            saved = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if hmac.compare_digest(str(saved.get("state", "")), state):
            return saved
    return None


def finish_web_auth(cfg: Config, redirect_uri: str, authorization_response: str,
                    user_id: int | None = None) -> None:
    """Échange le code reçu de Google contre un jeton (chaîne de l'administrateur ou d'un client Pro)."""
    import json

    saved_path = _state_path(cfg, user_id)
    if not saved_path.exists():
        raise ConfigError("Connexion YouTube expirée : recommencez depuis la page Réglages")
    saved = json.loads(saved_path.read_text(encoding="utf-8"))
    flow = _web_flow(cfg, redirect_uri, state=saved["state"])
    if saved.get("code_verifier"):
        flow.code_verifier = saved["code_verifier"]
    flow.fetch_token(authorization_response=authorization_response)
    token_path(cfg, user_id).write_text(flow.credentials.to_json(), encoding="utf-8")
    saved_path.unlink(missing_ok=True)


def _credentials(cfg: Config, user_id: int | None = None):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow

    token_path_ = token_path(cfg, user_id)
    creds = None
    if token_path_.exists():
        creds = Credentials.from_authorized_user_file(str(token_path_), SCOPES)
    if creds and creds.valid:
        return creds
    if creds and creds.expired and creds.refresh_token:
        from google.auth.exceptions import RefreshError

        try:
            creds.refresh(Request())
        except RefreshError as exc:
            _revoked(cfg, user_id, token_path_, exc)
    elif user_id is not None:
        raise ConfigError("Chaîne YouTube non connectée : page Compte → « Connecter ma chaîne YouTube »")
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


def _revoked(cfg: Config, user_id: int | None, path: Path, exc: Exception) -> None:
    """Jeton refusé par Google (expiré ou retiré : application Google en mode « test » = 7 jours).
    Le fichier est mis de côté pour que l'interface affiche « non connecté » (avant, elle restait sur
    « connecté » alors que plus rien ne passait), et la personne concernée est prévenue."""
    path.replace(path.with_name(path.stem + ".expire.json"))
    log.error("Connexion YouTube expirée%s : %s", "" if user_id is None else f" (client {user_id})", exc)
    try:
        from . import automation, notify
        from .db import DB

        d = DB(cfg.db_path)
        if user_id is None:
            automation.admin_alert(cfg, d, "youtube-expire", "🔌 YouTube déconnecté",
                                   "Google a expiré la connexion à votre chaîne : Réglages → « Connecter ma chaîne ».",
                                   "/settings")
        else:
            notify.notify(cfg, d, user_id, "🔌 Chaîne YouTube déconnectée",
                          "Reconnectez votre chaîne dans Compte pour que Clipper continue de publier.", "/compte")
    except Exception:  # noqa: BLE001
        pass
    where = "Réglages → « Connecter ma chaîne »" if user_id is None else "Compte → « Connecter ma chaîne YouTube »"
    raise ConfigError(f"Connexion YouTube expirée, à refaire : {where}") from exc


def _reason(exc) -> str:
    try:
        return exc.error_details[0].get("reason", "")  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        return ""


class YouTube:
    def __init__(self, cfg: Config, user_id: int | None = None):
        from googleapiclient.discovery import build

        creds = _credentials(cfg, user_id)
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
        """50 derniers uploads de la chaîne : [{id, title, published_at}] (2 unités de quota)."""
        ch = self._run(self.api.channels().list(part="contentDetails", mine=True))
        uploads = ch["items"][0]["contentDetails"]["relatedPlaylists"]["uploads"]
        items = self._run(self.api.playlistItems().list(part="snippet,contentDetails", playlistId=uploads,
                                                        maxResults=50))
        return [{"id": i["snippet"]["resourceId"]["videoId"], "title": i["snippet"]["title"],
                 "published_at": i.get("contentDetails", {}).get("videoPublishedAt") or i["snippet"].get("publishedAt")}
                for i in items.get("items", [])]

    def channel_info(self) -> tuple[str, str]:
        """(identifiant UC…, nom) de la chaîne connectée (1 unité)."""
        ch = self._run(self.api.channels().list(part="snippet", mine=True))
        items = ch.get("items") or []
        return (items[0]["id"], items[0]["snippet"]["title"]) if items else ("", "")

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

    def video_stats(self, video_ids: list[str]) -> dict[str, dict]:
        """Vues, j'aime et commentaires (1 unité par lot de 50) : {id: {views, likes, comments}}."""
        out: dict[str, dict] = {}
        for i in range(0, len(video_ids), 50):
            res = self._run(self.api.videos().list(part="statistics", id=",".join(video_ids[i:i + 50])))
            for item in res.get("items", []):
                st = item.get("statistics", {})
                out[item["id"]] = {"views": int(st.get("viewCount", 0)), "likes": int(st.get("likeCount", 0)),
                                   "comments": int(st.get("commentCount", 0))}
        return out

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
