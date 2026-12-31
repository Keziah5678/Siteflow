"""Transcription horodatée au mot avec locuteurs (Deepgram), mise en cache sur disque.

La réponse brute est conservée dans data/transcripts/<id>.deepgram.json :
si ce fichier existe, l'API n'est jamais rappelée.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from .config import Config
from .db import DB
from .log import get_logger

log = get_logger("transcription")

DEEPGRAM_URL = "https://api.deepgram.com/v1/listen"
SENTENCE_END = (".", "?", "!", "…")


@dataclass
class Word:
    text: str      # mot ponctué tel qu'affiché
    start: float
    end: float
    speaker: int


@dataclass
class Sentence:
    idx: int
    start: float
    end: float
    speaker: int
    text: str
    first_word: int  # index du premier mot dans la liste des mots
    last_word: int


# --- Appel au fournisseur ----------------------------------------------------

def extract_audio(video: Path, out: Path) -> Path:
    """Audio mono 16 kHz en Opus (~15 Mo/heure) : envoi rapide, qualité suffisante pour la STT."""
    if out.exists() and out.stat().st_size > 0:
        return out
    tmp = out.with_suffix(".tmp.ogg")
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(video), "-vn", "-ac", "1",
           "-ar", "16000", "-c:a", "libopus", "-b:a", "32k", str(tmp)]
    subprocess.run(cmd, check=True)
    tmp.replace(out)  # écriture atomique
    return out


def deepgram_request(cfg: Config, audio: Path, keyterms: list[str] | None = None) -> dict[str, Any]:
    """keyterms : noms propres et marques du dictionnaire du client, pour que Deepgram les reconnaisse."""
    key = cfg.secret("DEEPGRAM_API_KEY")
    params: dict[str, Any] = {
        "model": cfg.get("transcription.model", "nova-3"),
        "diarize": "true",
        "punctuate": "true",
        "smart_format": "true",
    }
    lang = cfg.get("transcription.language", "fr")
    if lang in (None, "auto"):
        params["detect_language"] = "true"
    else:
        params["language"] = lang
    def send(p: dict[str, Any]):
        with audio.open("rb") as fh:
            return httpx.post(
                DEEPGRAM_URL, params=p, content=fh,
                headers={"Authorization": f"Token {key}", "Content-Type": "audio/ogg"},
                timeout=httpx.Timeout(1800.0, connect=30.0),
            )

    resp = send({**params, "keyterm": keyterms} if keyterms else params)
    if resp.status_code == 400 and keyterms:
        # Mots-clés refusés (langue ou modèle qui ne les accepte pas) : transcription sans eux.
        log.warning("Deepgram refuse les mots-clés du dictionnaire : %s", resp.text[:200])
        resp = send(params)
    if resp.status_code != 200:
        raise RuntimeError(f"Deepgram a répondu {resp.status_code} : {resp.text[:300]}")
    return resp.json()


def transcribe(cfg: Config, db: DB, video_id: str) -> Path:
    """Transcrit une vidéo téléchargée. Ne paie jamais deux fois la même transcription."""
    raw_path = cfg.subdir("transcripts") / f"{video_id}.deepgram.json"
    if raw_path.exists():
        log.info("[%s] Transcription trouvée en cache", video_id)
        raw = json.loads(raw_path.read_text(encoding="utf-8"))
    else:
        row = db.video(video_id)
        audio = extract_audio(Path(row["file_path"]), cfg.subdir("audio") / f"{video_id}.ogg")
        log.info("[%s] Envoi à Deepgram (%s)…", video_id, cfg.get("transcription.model", "nova-3"))
        terms = None
        try:
            from . import captions
            owner = db.user(row["user_id"]) if row["user_id"] else db.user_by_email("admin")
            terms = captions.keyterms(captions.options(owner)["fixes"]) or None
        except Exception:  # noqa: BLE001 — le dictionnaire est un plus
            terms = None
        raw = deepgram_request(cfg, audio, terms) if terms else deepgram_request(cfg, audio)
        tmp = raw_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        tmp.replace(raw_path)
        minutes = float(raw.get("metadata", {}).get("duration", 0)) / 60
        cost = minutes * float(cfg.get("pricing.deepgram_per_minute", 0.0043))
        db.add_cost(video_id, "deepgram", "transcription", cost, {"minutes": round(minutes, 2)})
        audio.unlink(missing_ok=True)  # l'audio intermédiaire ne sert plus

    words = parse_deepgram(raw)
    if not words:
        # Vidéo sans paroles (sport, concert, gaming…) : ce n'est pas une erreur, la sélection
        # cherchera alors les temps forts au son (highlights.py).
        log.info("[%s] Aucun mot reconnu : vidéo sans paroles, temps forts cherchés au son", video_id)
    speakers = len({w.speaker for w in words})
    alt = raw["results"]["channels"][0]
    language = alt.get("detected_language") or cfg.get("transcription.language")
    db.save_transcript(video_id, "deepgram", str(raw_path), len(words), speakers, language)
    log.info("[%s] Transcrite : %d mots, %d locuteur(s)", video_id, len(words), speakers)
    return raw_path


# --- Lecture et découpage en phrases ----------------------------------------

def parse_deepgram(raw: dict[str, Any]) -> list[Word]:
    alts = raw["results"]["channels"][0]["alternatives"]
    return [
        Word(text=w.get("punctuated_word") or w["word"], start=float(w["start"]),
             end=float(w["end"]), speaker=int(w.get("speaker", 0)))
        for w in alts[0].get("words", [])
    ]


def load_words(db: DB, video_id: str) -> list[Word]:
    row = db.transcript(video_id)
    if not row:
        raise RuntimeError("Pas de transcription pour cette vidéo")
    return parse_deepgram(json.loads(Path(row["raw_path"]).read_text(encoding="utf-8")))


def build_sentences(words: list[Word], max_words: int = 80) -> list[Sentence]:
    """Regroupe les mots en phrases : fin sur ponctuation forte ou changement de locuteur.

    `max_words` coupe les tirades sans ponctuation pour garder des repères fins.
    """
    sentences: list[Sentence] = []
    buf: list[int] = []

    def flush() -> None:
        if not buf:
            return
        first, last = buf[0], buf[-1]
        sentences.append(Sentence(
            idx=len(sentences), start=words[first].start, end=words[last].end,
            speaker=words[first].speaker,
            text=" ".join(words[i].text for i in buf), first_word=first, last_word=last,
        ))
        buf.clear()

    for i, w in enumerate(words):
        if buf and w.speaker != words[buf[-1]].speaker:
            flush()
        buf.append(i)
        if w.text.endswith(SENTENCE_END) or len(buf) >= max_words:
            flush()
    flush()
    return sentences


def fmt_ts(seconds: float) -> str:
    """12.3 -> '0:12' ; 3725 -> '1:02:05'."""
    s = int(seconds)
    h, m, sec = s // 3600, (s % 3600) // 60, s % 60
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"
