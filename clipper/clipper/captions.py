"""Sous-titres : réglages du client (lot 3 du dossier d'améliorations).

- Dictionnaire personnel : « clipeur = Clipper », une correction par ligne, appliquée aux mots des
  sous-titres (et donné à Deepgram comme mots-clés pour les vidéos suivantes).
- Masquage des gros mots (option) : « putain » → « p***** ».
- Couleur et taille du texte, par-dessus le style choisi.
- Export `.srt` d'un clip.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import replace

from .transcript import Word

MAX_FIXES = 100
COLORS = {  # nom → couleur ASS (&H00BBGGRR)
    "style": None, "or": "&H003DC2FF", "blanc": "&H00FFFFFF", "cyan": "&H00FFDC50",
    "rose": "&H00A307F1", "vert": "&H0066E07A",
}
COLOR_LABELS = {"style": "Celle du style", "or": "Or", "blanc": "Blanc", "cyan": "Cyan", "rose": "Rose", "vert": "Vert"}
SIZES = {"petit": 0.85, "normal": 1.0, "grand": 1.2}
SIZE_LABELS = {"petit": "Petite", "normal": "Normale", "grand": "Grande"}

# Petits mots à ne jamais laisser seuls en fin de groupe (« le », « de », « à »…).
SMALL_WORDS = {
    "le", "la", "les", "l'", "un", "une", "des", "du", "de", "d'", "à", "au", "aux", "en", "et", "ou", "mais",
    "je", "j'", "tu", "il", "elle", "on", "nous", "vous", "ils", "elles", "ce", "c'", "ça", "se", "s'", "ne",
    "n'", "que", "qu'", "qui", "pour", "par", "sur", "dans", "avec", "sans", "mon", "ma", "mes", "ton", "ta",
    "tes", "son", "sa", "ses", "notre", "votre", "leur", "leurs", "cette", "ces", "y", "a", "est", "si",
}

SWEARS = {
    "putain", "putains", "merde", "merdes", "merdique", "connard", "connards", "connasse", "connasses", "con",
    "conne", "cons", "salope", "salopes", "salaud", "salauds", "enculé", "enculés", "encule", "enculer",
    "bordel", "chier", "fdp", "pute", "putes", "nique", "niquer", "niqué", "batard", "bâtard", "bâtards",
    "foutre", "pétasse", "pd", "ntm", "tg", "fuck", "shit", "bitch",
}


def _norm(text: str) -> str:
    """Mot comparable : minuscules, sans ponctuation autour (les accents restent)."""
    return unicodedata.normalize("NFC", text).strip(" .,;:!?…«»\"'()[]").lower()


def parse_dictionary(text: str) -> list[tuple[str, str]]:
    """« mauvais = bon » ou « mauvais → bon », une correction par ligne (100 au plus)."""
    out: list[tuple[str, str]] = []
    for line in str(text or "").splitlines():
        m = re.match(r"\s*(.+?)\s*(?:=|→|->|:)\s*(.+?)\s*$", line)
        if not m:
            continue
        wrong, right = _norm(m.group(1)), " ".join(m.group(2).split())[:60]
        if wrong and right and len(wrong) <= 60 and (wrong, right) not in out:
            out.append((wrong, right))
        if len(out) >= MAX_FIXES:
            break
    return out


def dictionary_text(fixes: list[tuple[str, str]]) -> str:
    return "\n".join(f"{a} = {b}" for a, b in fixes)


def keyterms(fixes: list[tuple[str, str]], limit: int = 50) -> list[str]:
    """Mots justes du dictionnaire, donnés à Deepgram pour qu'il les reconnaisse du premier coup."""
    seen: list[str] = []
    for _wrong, right in fixes:
        if right not in seen:
            seen.append(right)
    return seen[:limit]


def mask_word(text: str) -> str:
    """« Putain, » → « P*****, » (la ponctuation et la première lettre restent)."""
    core = _norm(text)
    if core not in SWEARS:
        return text
    i = text.lower().find(core)
    return text[:i] + text[i] + "*" * (len(core) - 1) + text[i + len(core):]


def apply_fixes(words: list[Word], fixes: list[tuple[str, str]], mask: bool = False) -> list[Word]:
    """Mots corrigés pour les sous-titres. Une correction peut viser 1 à 3 mots qui se suivent
    (« clip heure = Clipper ») ; le temps du groupe remplacé est conservé."""
    by_len: dict[int, dict[tuple[str, ...], str]] = {}
    for wrong, right in fixes:
        key = tuple(wrong.split())
        if 1 <= len(key) <= 3:
            by_len.setdefault(len(key), {})[key] = right
    out: list[Word] = []
    i = 0
    while i < len(words):
        done = False
        for n in (3, 2, 1):
            table = by_len.get(n)
            if not table or i + n > len(words):
                continue
            key = tuple(_norm(w.text) for w in words[i:i + n])
            if key in table:
                last = words[i + n - 1].text
                tail = last[len(last.rstrip(".,;:!?…")):]  # ponctuation de fin gardée
                out.append(replace(words[i], text=table[key] + tail, end=words[i + n - 1].end))
                i += n
                done = True
                break
        if not done:
            out.append(words[i])
            i += 1
    if mask:
        out = [replace(w, text=mask_word(w.text)) for w in out]
    return out


def options(user) -> dict:
    """Réglages des sous-titres d'un compte : {color, size, mask, fixes}."""
    keys = user.keys() if user is not None and hasattr(user, "keys") else ()
    try:
        raw = json.loads(user["caption_opts"] or "{}") if "caption_opts" in keys else {}
    except ValueError:
        raw = {}
    color = raw.get("color") if raw.get("color") in COLORS else "style"
    size = raw.get("size") if raw.get("size") in SIZES else "normal"
    fixes = parse_dictionary(user["word_fix"] or "") if "word_fix" in keys else []
    return {"color": color, "size": size, "mask": bool(raw.get("mask")), "fixes": fixes}


def _srt_time(t: float) -> str:
    ms = int(round(max(0.0, t) * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def to_srt(groups: list[tuple]) -> str:
    """Fichier .srt à partir des groupes de `cut.caption_groups` (temps relatifs au clip)."""
    blocks = []
    for n, g in enumerate(groups, 1):
        blocks.append(f"{n}\n{_srt_time(g[0])} --> {_srt_time(g[1])}\n{g[2]}\n")
    return "\n".join(blocks)
