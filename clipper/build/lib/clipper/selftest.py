"""Diagnostic du téléchargement YouTube depuis le serveur.

Lancé au démarrage si la variable CLIPPER_SELFTEST_URL est définie : essaie plusieurs
réglages de yt-dlp et écrit le résultat de chacun dans les journaux.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import threading

from .config import Config
from .log import get_logger

log = get_logger("diagnostic")

TEST_URL = "https://www.youtube.com/watch?v=aqz-KE-bpKQ"  # vidéo publique sous licence libre
CLIENTS = ["default", "tv", "web_safari", "mweb", "android_vr", "ios", "tv_simply", "web_embedded"]


def _try(cfg: Config, url: str, client: str, download: bool, use_proxy: bool = True) -> str:
    from .ingest import _ydl

    extra: dict = {"skip_download": not download}
    if client != "default":
        extra["extractor_args"] = {"youtube": {"player_client": [client]}}
    tmp = tempfile.mkdtemp()
    if download:
        extra.update({"format": "worstaudio/worst", "outtmpl": f"{tmp}/%(id)s.%(ext)s"})
    try:
        with _ydl(cfg, extra, use_proxy=use_proxy) as ydl:
            info = ydl.extract_info(url, download=download)
        n = len(info.get("formats") or [])
        size = sum(f.stat().st_size for f in __import__("pathlib").Path(tmp).glob("*")) if download else 0
        return f"OK ({n} formats{f', {size} octets téléchargés' if download else ''})"
    except Exception as exc:  # noqa: BLE001
        return "ÉCHEC : " + str(exc).replace("\n", " ")[:160]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def run(cfg: Config, url: str) -> None:
    import yt_dlp

    log.info("Diagnostic YouTube : yt-dlp %s, deno %s, url %s", yt_dlp.version.__version__,
             "présent" if shutil.which("deno") else "absent", url)
    for client in CLIENTS:
        res = _try(cfg, url, client, download=False)
        log.info("Diagnostic [%s] lecture : %s", client, res)
        if res.startswith("OK"):
            log.info("Diagnostic [%s] téléchargement : %s", client, _try(cfg, url, client, download=True))
    log.info("Diagnostic terminé")


def start_if_requested(cfg: Config) -> None:
    url = os.environ.get("CLIPPER_SELFTEST_URL")
    if url:
        threading.Thread(target=run, args=(cfg, url), daemon=True, name="diagnostic").start()
