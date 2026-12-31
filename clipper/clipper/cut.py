"""Découpe ffmpeg : précise à la frame, fondu audio, volume normalisé (−14 LUFS).

Deux formats : horizontal 1920×1080 (YouTube) ou vertical 1080×1920 (TikTok, Reels, Shorts),
recadré sur le visage principal, avec sous-titres incrustés mot à mot.

Le `-ss` placé avant `-i` avec réencodage est précis à la frame (ffmpeg décode depuis
l'image clé précédente et jette ce qui précède). La normalisation se fait en deux
passes avec le filtre loudnorm : mesure, puis correction linéaire.
"""

from __future__ import annotations

import json
import re
import hashlib
import subprocess
from pathlib import Path

from .config import Config
from . import captions
from .db import DB
from .log import get_logger

log = get_logger("decoupe")


def signature(start: float, end: float) -> str:
    return f"{start:.3f}-{end:.3f}"


# Texte posé sur le clip, réglable par l'utilisateur (galerie → « Texte sur la vidéo »).
TEXT_POSITIONS = ("haut", "milieu", "bas", "aucun")
DEFAULT_SUB_POS, DEFAULT_TITLE_POS = "bas", "aucun"


def text_settings(clip) -> tuple[str, str, str]:
    """(position des sous-titres, position du titre, texte du titre) d'un clip."""
    keys = clip.keys() if hasattr(clip, "keys") else ()
    sub = clip["sub_pos"] if "sub_pos" in keys and clip["sub_pos"] in TEXT_POSITIONS else DEFAULT_SUB_POS
    tpos = clip["title_pos"] if "title_pos" in keys and clip["title_pos"] in TEXT_POSITIONS else DEFAULT_TITLE_POS
    text = (clip["overlay_title"] if "overlay_title" in keys else None) or ""
    if tpos == "aucun" or not text.strip():
        tpos, text = "aucun", ""
    return sub, tpos, text.strip()


def hook_text(clip) -> str:
    """Texte d'accroche du clip (affiché 2-3 s au début) ; vide = aucun."""
    keys = clip.keys() if hasattr(clip, "keys") else ()
    return " ".join(str((clip["hook"] if "hook" in keys else None) or "").split())


def clip_signature(clip) -> str:
    """Signature de la découpe : les bornes, plus le texte s'il n'est pas réglé par défaut."""
    sig = signature(clip["start"], clip["end"])
    sub, tpos, text = text_settings(clip)
    if (sub, tpos) != (DEFAULT_SUB_POS, DEFAULT_TITLE_POS):
        sig += "|" + hashlib.sha1(f"{sub}|{tpos}|{text}".encode()).hexdigest()[:10]
    keys = clip.keys() if hasattr(clip, "keys") else ()
    framing = (clip["framing"] if "framing" in keys else None) or "auto"
    frame_x = clip["frame_x"] if "frame_x" in keys else None
    if framing != "auto" or frame_x is not None:  # cadrage imposé par le client
        sig += f"|c{framing}{'' if frame_x is None else f'{frame_x:.2f}'}"
    fix = (clip["word_fix"] if "word_fix" in keys else None) or ""
    if fix:  # mots corrigés sur ce clip (écran de relecture)
        sig += "|w" + hashlib.sha1(fix.encode()).hexdigest()[:8]
    hook = hook_text(clip)
    if hook:  # les anciens clips n'ont pas d'accroche : leur signature ne change pas
        sig += "|h" + hashlib.sha1(hook.encode()).hexdigest()[:8]
    return sig


def text_layout(landscape: bool, sub_pos: str, title_pos: str) -> dict:
    """Place sous-titres et titre : {"sub": (alignement, marge), "title": (…)} au format ASS.

    On n'utilise que l'ancrage en bas (2) ou en haut (8) avec une marge calculée, pour pouvoir
    empiler le titre et les sous-titres quand ils sont mis au même endroit.
    En vertical, les marges évitent les boutons de TikTok / Shorts (haut et bas de l'écran)."""
    h = 1080 if landscape else 1920
    sub_size, title_size = (72, 60) if landscape else (86, 68)
    top, bottom = (70, 70) if landscape else (300, 560)
    sub_h, title_h, gap = round(sub_size * 1.5), round(title_size * 2.7), 24
    out: dict = {}
    if sub_pos == title_pos and sub_pos != "aucun":
        if sub_pos == "haut":
            out["title"] = (8, top)
            out["sub"] = (8, top + title_h + gap)
        elif sub_pos == "bas":
            out["sub"] = (2, bottom)
            out["title"] = (2, bottom + sub_h + gap)
        else:
            y = h // 2 - (title_h + gap + sub_h) // 2
            out["title"] = (8, y)
            out["sub"] = (8, y + title_h + gap)
        return out
    for key, pos, block in (("sub", sub_pos, sub_h), ("title", title_pos, title_h)):
        if pos == "haut":
            out[key] = (8, top)
        elif pos == "bas":
            out[key] = (2, bottom)
        elif pos == "milieu":
            out[key] = (8, h // 2 - block // 2)
    return out


def measure_loudness(src: Path, start: float, duration: float, target: float) -> dict | None:
    """Première passe loudnorm sur l'audio du segment. None si la mesure échoue (silence…)."""
    cmd = ["ffmpeg", "-hide_banner", "-nostats", "-ss", f"{start:.3f}", "-i", str(src),
           "-t", f"{duration:.3f}", "-vn",
           "-af", f"loudnorm=I={target}:TP=-1.5:LRA=11:print_format=json", "-f", "null", "-"]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    match = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", proc.stderr, flags=re.S)
    if proc.returncode != 0 or not match:
        return None
    data = json.loads(match.group(0))
    try:
        if float(data["input_i"]) == float("-inf") or data["input_i"] == "-inf":
            return None
    except ValueError:
        return None
    return data


# --- Rythme : blancs raccourcis (lot 5) -----------------------------------------------------

TRIM_MODES = {"aucun": None, "normal": 0.6, "serre": 0.35}   # blanc plus long que… (s) → raccourci
TRIM_LABELS = {"aucun": "Ne rien couper", "normal": "Couper les longs blancs", "serre": "Rythme serré (TikTok)"}
TRIM_KEEP = 0.1  # on garde 0,1 s de silence de chaque côté de la coupe (≈ 0,2 s de blanc en tout)


def keep_segments(words: list, start: float, end: float, gap: float) -> list[tuple[float, float]]:
    """Morceaux du clip à garder (temps relatifs au clip) : tout, sauf le milieu des blancs de plus de
    `gap` secondes entre deux mots (pauses, « euh » que Deepgram n'écrit pas, respirations)."""
    inside = sorted((w for w in words if w.end > start and w.start < end), key=lambda w: w.start)
    segs: list[tuple[float, float]] = []
    cur = 0.0
    for a, b in zip(inside, inside[1:]):
        if b.start - a.end > gap:
            cut_from, cut_to = a.end - start + TRIM_KEEP, b.start - start - TRIM_KEEP
            if cut_to - cut_from > 0.05:
                segs.append((round(cur, 3), round(cut_from, 3)))
                cur = cut_to
    segs.append((round(cur, 3), round(end - start, 3)))
    return [(a, b) for a, b in segs if b - a > 0.04]


def remap_time(t: float, segs: list[tuple[float, float]]) -> float:
    """Temps dans le clip raccourci d'un instant du clip d'origine (un instant coupé va au raccord)."""
    out = 0.0
    for a, b in segs:
        if t <= a:
            return out
        if t <= b:
            return out + t - a
        out += b - a
    return out


def remap_words(words: list, start: float, segs: list[tuple[float, float]]) -> list:
    """Mots recalés sur le clip raccourci, toujours exprimés en temps de la source (start + temps du clip) :
    les sous-titres restent synchronisés après les coupes."""
    from dataclasses import replace as _replace

    return [_replace(w, start=start + remap_time(w.start - start, segs), end=start + remap_time(w.end - start, segs))
            for w in words]


def _select_expr(segs: list[tuple[float, float]]) -> str:
    return "+".join(f"between(t,{a:.3f},{b:.3f})" for a, b in segs)


def audio_filter(duration: float, fade: float, target: float, measured: dict | None) -> str:
    if measured:
        norm = (f"loudnorm=I={target}:TP=-1.5:LRA=11:measured_I={measured['input_i']}"
                f":measured_TP={measured['input_tp']}:measured_LRA={measured['input_lra']}"
                f":measured_thresh={measured['input_thresh']}:offset={measured['target_offset']}"
                f":linear=true")
    else:
        norm = f"loudnorm=I={target}:TP=-1.5:LRA=11"
    # loudnorm suréchantillonne en interne : retour à 48 kHz. Les fondus viennent après la
    # normalisation pour ne pas fausser la mesure.
    fade_out = max(0.0, duration - fade)
    return (f"{norm},aresample=48000,afade=t=in:st=0:d={fade},"
            f"afade=t=out:st={fade_out:.3f}:d={fade}")


FONTS_DIR = Path(__file__).resolve().parent / "assets" / "fonts"


def face_center(src: Path, start: float, end: float, samples: int = 7) -> float:
    """Position horizontale (0 à 1) du visage principal sur le segment ; 0,5 si aucun visage."""
    center, _found, _aspect = face_track(src, start, end, samples)
    return center


def vertical_layout(src: Path, start: float, end: float) -> tuple[str, float]:
    """Mise en page d'un clip vertical : « visage » (recadré sur la personne qui parle) ou « flou »
    (image entière en pleine largeur sur un fond flou : jeu vidéo, sport, écran, sans visage).
    Une source déjà verticale est simplement cadrée."""
    center, found, aspect = face_track(src, start, end)
    if aspect and aspect < 0.8:   # source verticale ou presque : rien à recadrer
        return "plein", 0.5
    return ("visage", center) if found >= 0.5 else ("flou", 0.5)


def face_track(src: Path, start: float, end: float, samples: int = 7) -> tuple[float, float, float]:
    """(centre horizontal du visage principal, part des images où un visage est vu, largeur/hauteur de la source)."""
    import cv2

    detector = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    cap = cv2.VideoCapture(str(src))
    centers: list[float] = []
    tried = 0
    aspect = 0.0
    try:
        for i in range(samples):
            t = start + (end - start) * (i + 0.5) / samples
            cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
            ok, img = cap.read()
            if not ok:
                continue
            h, w = img.shape[:2]
            tried += 1
            aspect = w / h if h else 0.0
            scale = 640 / w if w > 640 else 1.0
            gray = cv2.cvtColor(cv2.resize(img, None, fx=scale, fy=scale), cv2.COLOR_BGR2GRAY)
            faces = detector.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=6,
                                              minSize=(gray.shape[1] // 20, gray.shape[1] // 20))
            if len(faces):
                x, _y, fw, _fh = max(faces, key=lambda f: f[2] * f[3])
                centers.append((x + fw / 2) / gray.shape[1])
    finally:
        cap.release()
    found = len(centers) / tried if tried else 0.0
    if not centers:
        return 0.5, 0.0, aspect
    centers.sort()
    return round(centers[len(centers) // 2], 4), found, aspect  # médiane : un faux positif ne fait pas sauter le cadre


def _ass_time(t: float) -> str:
    cs = int(round(max(0.0, t) * 100))
    h, rem = divmod(cs, 360000)
    m, rem = divmod(rem, 6000)
    sec, cs = divmod(rem, 100)
    return f"{h}:{m:02d}:{sec:02d}.{cs:02d}"


def caption_groups(words: list, start: float, end: float, max_words: int = 3,
                   with_words: bool = False) -> list[tuple]:
    """Petits groupes de mots (≤ 3) calés sur le temps du clip, comme les sous-titres TikTok.

    with_words : ajoute à chaque groupe la liste (début, fin, mot) de ses mots (style karaoké).
    """
    groups: list[tuple] = []
    cur: list = []

    def flush() -> None:
        if cur:
            timed = [(max(0.0, w.start - start), min(end, w.end) - start, w.text) for w in cur]
            groups.append((timed[0][0], timed[-1][1], " ".join(w.text for w in cur), timed))
            cur.clear()

    from .captions import SMALL_WORDS

    for w in words:
        if w.end <= start or w.start >= end:
            continue
        if cur and w.start - cur[-1].end > 0.6:
            flush()
        elif cur and len(cur) >= max_words:
            # Ne pas laisser « le », « de », « à »… seul en fin de groupe : il passe au groupe suivant.
            carry = cur.pop() if len(cur) > 1 and cur[-1].text.lower().strip(",") in SMALL_WORDS else None
            flush()
            if carry is not None:
                cur.append(carry)
        cur.append(w)
        if w.text[-1:] in ".!?,;:":
            flush()
    flush()
    # Chaque groupe reste affiché jusqu'au suivant (pas de clignotement entre deux mots).
    out = []
    for i, (a, b, txt, timed) in enumerate(groups):
        if i + 1 < len(groups) and groups[i + 1][0] - b < 0.6:
            b = max(b, groups[i + 1][0])
        out.append((a, b, txt, timed) if with_words else (a, b, txt))
    return out


# Styles de sous-titres proposés aux clients (couleurs ASS en &HAABBGGRR).
# key : (nom affiché, couleur du texte, contour, fond, BorderStyle, épaisseur du contour, ombre, couleur du mot actif ou None)
CAPTION_STYLES = {
    "classique": ("Classique", "&H00FFFFFF", "&H00000000", "&H64000000", 1, 7, 2, None),
    "karaoke": ("Karaoké", "&H00FFFFFF", "&H00000000", "&H64000000", 1, 7, 2, "&H003DC2FF"),
    "jaune": ("Jaune", "&H003DC2FF", "&H00000000", "&H64000000", 1, 7, 2, None),
    "neon": ("Néon", "&H00FFFFFF", "&H00A307F1", "&H80A307F1", 1, 6, 4, None),
    "boite": ("Encadré", "&H00FFFFFF", "&H00160512", "&H00160512", 3, 14, 0, None),
}
DEFAULT_CAPTION_STYLE = "classique"


def caption_style(name: str | None) -> str:
    return name if name in CAPTION_STYLES else DEFAULT_CAPTION_STYLE


def _clean(text: str) -> str:
    return text.replace("\\", "").replace("{", "(").replace("}", ")").upper()


CAPTIONED_FORMATS = ("vertical", "paysage")  # formats aux sous-titres incrustés


def write_ass(groups: list[tuple], out: Path, style: str = DEFAULT_CAPTION_STYLE, landscape: bool = False,
              sub_pos: str = DEFAULT_SUB_POS, title: str = "", title_pos: str = "aucun",
              duration: float = 0.0, hook: str = "", hook_seconds: float = 2.5,
              color: str | None = None, scale: float = 1.0) -> Path:
    """color : couleur ASS choisie par le client (le mot actif en karaoké, sinon tout le texte) ;
    scale : taille du texte (0,85 / 1 / 1,2)."""
    _, primary, outline, back, border, thick, shadow, active = CAPTION_STYLES[caption_style(style)]
    if color:
        active, primary = (color, primary) if active else (None, color)
    # Vertical : 1080 × 1920, texte au tiers bas. Paysage : 1920 × 1080, texte en bas.
    w, h, size, margin_h, margin_v = (1920, 1080, 72, 160, 70) if landscape else (1080, 1920, 86, 80, 560)
    size = round(size * max(0.7, min(1.4, scale or 1.0)))
    if not title.strip():
        title_pos = "aucun"
    place = text_layout(landscape, sub_pos, title_pos)
    align, margin_v = place.get("sub", (2, margin_v))
    t_align, t_margin = place.get("title", (8, 0))
    t_size = 60 if landscape else 68
    # L'accroche se place en haut, sous le titre et les sous-titres s'ils y sont déjà.
    hook_margin = 70 if landscape else 300
    if title_pos == "haut":
        hook_margin += round(t_size * 2.7) + 24
    if sub_pos == "haut":
        hook_margin += round(size * 1.5) + 24
    head = (f"[Script Info]\nScriptType: v4.00+\nPlayResX: {w}\nPlayResY: {h}\nWrapStyle: 0\n\n"
            "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
            "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, "
            "Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
            f"Style: Clip,Inter Display Black,{size},{primary},{primary},{outline},{back},1,0,0,0,"
            f"100,100,0,0,{border},{thick},{shadow},{align},{margin_h},{margin_h},{margin_v},1\n"
            f"Style: Titre,Inter Display Black,{t_size},&H00FFFFFF,&H00FFFFFF,&H59000000,&H59000000,1,0,0,0,"
            f"100,100,0,0,3,14,0,{t_align},{margin_h},{margin_h},{t_margin},1\n"
            # Accroche : texte sombre sur bandeau or (couleur de la marque), en haut, les 2-3 premières secondes.
            f"Style: Accroche,Inter Display Black,{t_size + 8},&H00160512,&H00160512,&H003DC2FF,&H003DC2FF,1,0,0,0,"
            f"100,100,0,0,3,18,0,8,{margin_h},{margin_h},{hook_margin},1\n\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")
    lines = []
    if title_pos != "aucun":
        # Titre affiché pendant tout le clip, dans un bandeau sombre.
        lines.append(f"Dialogue: 1,{_ass_time(0)},{_ass_time(max(duration, 0.1))},Titre,,0,0,0,,"
                     f"{title.strip().replace(chr(92), '').replace('{', '(').replace('}', ')')}")
    hook = " ".join(hook.split())
    if hook and hook_seconds > 0:
        end = min(hook_seconds, duration) if duration else hook_seconds
        lines.append(f"Dialogue: 2,{_ass_time(0)},{_ass_time(end)},Accroche,,0,0,0,,{_clean(hook)}")
    groups = groups if sub_pos != "aucun" else []
    for g in groups:
        a, b, text = g[0], g[1], g[2]
        timed = g[3] if len(g) > 3 else None
        if active and timed and len(timed) > 1:
            # Karaoké : le groupe reste affiché, le mot prononcé passe en couleur.
            for i, (wa, _wb, _w) in enumerate(timed):
                sa = a if i == 0 else wa
                sb = timed[i + 1][0] if i + 1 < len(timed) else b
                if sb <= sa:
                    continue
                parts = [("{\\c" + active + "&}" + _clean(w) + "{\\c" + primary + "&}") if j == i else _clean(w)
                         for j, (_x, _y, w) in enumerate(timed)]
                lines.append(f"Dialogue: 0,{_ass_time(sa)},{_ass_time(sb)},Clip,,0,0,0,,{' '.join(parts)}")
        else:
            lines.append(f"Dialogue: 0,{_ass_time(a)},{_ass_time(b)},Clip,,0,0,0,,{_clean(text)}")
    out.write_text(head + "\n".join(lines) + "\n", encoding="utf-8")
    return out


def _filter_path(path: Path) -> str:
    return str(path).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")


def _x(cx: float | str) -> str:
    """Centre du cadre : nombre (0-1) ou expression ffmpeg en fonction de t (cadrage plan par plan)."""
    return f"{cx:.4f}" if isinstance(cx, (int, float)) else str(cx)


def video_filter(fmt: str, cx: float | str = 0.5, ass: Path | None = None, layout: str = "visage",
                 duo: tuple[float, float] = (0.3, 0.7)) -> str:
    if fmt != "vertical":
        vf = ("scale=1920:1080:force_original_aspect_ratio=decrease:flags=lanczos,"
              "pad=1920:1080:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1")
        if ass:
            vf += f",subtitles=filename='{_filter_path(ass)}':fontsdir='{_filter_path(FONTS_DIR)}'"
        return vf + ",format=yuv420p"
    if layout == "flou":
        # Image entière en pleine largeur (1080 px), centrée sur un fond flou tiré de la même vidéo.
        # Le fond est flouté en petit puis agrandi : rapide, et sans bandes noires.
        vf = ("split=2[fond][avant];"
              "[fond]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,boxblur=12:2,"
              "eq=brightness=-0.12:saturation=1.15,scale=1080:1920:flags=bilinear[f];"
              "[avant]scale=1080:-2:flags=lanczos[a];"
              "[f][a]overlay=(W-w)/2:(H-h)/2-120,setsar=1")
        if ass:
            vf += f",subtitles=filename='{_filter_path(ass)}':fontsdir='{_filter_path(FONTS_DIR)}'"
        return vf + ",format=yuv420p"
    if layout == "plein":
        # Source déjà verticale : simple cadrage plein écran.
        vf = (f"crop=w='min(iw,trunc(ih*9/32)*2)':h=ih:x='min(max(0,{_x(cx)}*iw-ow/2),iw-ow)':y=0,"
              "scale=1080:1920:force_original_aspect_ratio=decrease:flags=lanczos,"
              "pad=1080:1920:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1")
    elif layout == "duo":
        # Deux personnes côte à côte : chacune dans un cadre 9:8 (1080 × 960), empilés haut / bas.
        a, b = duo
        crop = "crop=w='min(iw,trunc(ih*0.8*9/16)*2)':h='trunc(ih*0.8/2)*2':y='trunc(ih*0.04/2)*2':x='min(max(0,{c:.4f}*iw-ow/2),iw-ow)'"
        vf = ("split=2[g][d];"
              f"[g]{crop.format(c=a)},scale=1080:960:flags=lanczos,setsar=1[h];"
              f"[d]{crop.format(c=b)},scale=1080:960:flags=lanczos,setsar=1[b];"
              "[h][b]vstack=inputs=2,setsar=1")
    else:
        # « visage » (12/12/2026) : un cadre 4:5 centré sur la personne (au lieu d'une bande 9:16 très
        # zoomée et floue), agrandi d'à peine 1,25× en 1080 × 1350, sur un fond flou de la même vidéo ;
        # les sous-titres tombent sous l'image, comme sur TikTok.
        vf = ("split=2[fond][avant];"
              "[fond]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,boxblur=12:2,"
              "eq=brightness=-0.12:saturation=1.15,scale=1080:1920:flags=bilinear[f];"
              f"[avant]crop=w='min(iw,trunc(ih*4/10)*2)':h=ih:x='min(max(0,{_x(cx)}*iw-ow/2),iw-ow)':y=0,"
              "scale=1080:-2:flags=lanczos,unsharp=5:5:0.5[a];"
              "[f][a]overlay=(W-w)/2:(H-h)/2-120,setsar=1")
    if ass:
        vf += f",subtitles=filename='{_filter_path(ass)}':fontsdir='{_filter_path(FONTS_DIR)}'"
    return vf + ",format=yuv420p"


TIKTOK_SUFFIX = "_9x16.mp4"  # version 9:16 en haute qualité (crf 18 depuis le 21/12/2026, avant 14)


def tiktok_version(clip: Path) -> Path:
    """Version 9:16 (1080 × 1920) d'un clip 16:9 pour TikTok / Reels / Shorts : l'image entière en pleine
    largeur sur un fond flou (sous-titres déjà incrustés). Gardée à côté du clip, refaite s'il change."""
    out = clip.with_name(clip.stem + TIKTOK_SUFFIX)
    if out.exists() and out.stat().st_mtime >= clip.stat().st_mtime:
        return out
    tmp = out.with_suffix(".tmp.mp4")
    proc = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(clip),
                           "-map", "0:v:0", "-map", "0:a:0?", "-vf", video_filter("vertical", layout="flou"),
                           "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-profile:v", "high",
                           "-c:a", "copy", "-movflags", "+faststart", str(tmp)], capture_output=True, text=True)
    if proc.returncode != 0:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"ffmpeg a échoué : {proc.stderr.strip()[-400:]}")
    tmp.replace(out)
    return out


def cut_clip(cfg: Config, src: Path, out: Path, start: float, end: float,
             words: list | None = None, style: str | None = None,
             text: tuple[str, str, str] = (DEFAULT_SUB_POS, DEFAULT_TITLE_POS, ""),
             cfr_fps: float | None = None, hook: str = "", caption_opts: dict | None = None,
             framing: str | None = None, frame_x: float | None = None, trim: str | None = None,
             logo: Path | None = None) -> str | None:
    """cfr_fps : fréquence d'images constante imposée (source à images par seconde variables, contrôle
    d'import `ingest.media_info`) ; sans elle, le son se décale sur les vidéos de téléphone."""
    duration = end - start
    gap = TRIM_MODES.get(trim or "aucun")
    segs = keep_segments(words, start, end, gap) if gap and words else []
    if len(segs) < 2:
        segs = []  # aucun blanc assez long : rien à couper
    if segs:
        words = remap_words(words, start, segs)
        duration = sum(b - a for a, b in segs)
    fade = float(cfg.get("clips.fade_s", 0.3))
    target = float(cfg.get("clips.loudness_lufs", -14))
    measured = measure_loudness(src, start, duration, target)
    fmt = cfg.get("format") or "horizontal"
    ass = None
    sub_pos, title_pos, title = text
    with_subs = fmt in CAPTIONED_FORMATS and cfg.get("captions") and words and sub_pos != "aucun"
    hook_s = float(cfg.get("clips.hook_seconds", 2.5) or 0)
    hook = hook if fmt in CAPTIONED_FORMATS and hook_s > 0 else ""
    if with_subs or (title_pos != "aucun" and title) or hook:
        style = caption_style(style or cfg.get("caption_style"))
        opts = caption_opts or {}
        if with_subs and (opts.get("fixes") or opts.get("mask")):
            from .captions import apply_fixes
            words = apply_fixes(words, opts.get("fixes") or [], bool(opts.get("mask")))
        groups = (caption_groups(words, start, start + duration, with_words=CAPTION_STYLES[style][7] is not None)
                  if with_subs else [])
        ass = write_ass(groups, out.with_suffix(".ass"), style, landscape=fmt != "vertical",
                        sub_pos=sub_pos, title=title, title_pos=title_pos, duration=duration,
                        hook=hook, hook_seconds=hook_s, color=_color(opts.get("color")),
                        scale=_scale(opts.get("size")))
    layout, cx, duo = "visage", 0.5, (0.3, 0.7)
    if fmt == "vertical":
        from .framing import plan_for
        plan = plan_for(src, start, end, framing, frame_x)
        layout, cx, duo = plan.layout, plan.x, plan.duo
        log.info("Cadrage %s (%d plan(s))", layout, plan.shots)
    if segs or (logo and logo.exists()):
        # Ordre : coupes (temps d'origine, pour le cadrage plan par plan) → mise en page → logo →
        # temps recalés → sous-titres (déjà recalés sur le clip raccourci).
        vf = video_filter(fmt, cx, None, layout, duo)
        if segs:
            vf = f"select='{_select_expr(segs)}'," + vf
        if logo and logo.exists():
            lw = 150 if fmt == "vertical" else 200
            vf += (f"[base];movie=filename='{_filter_path(logo)}',scale={lw}:-1,format=rgba,"
                   "colorchannelmixer=aa=0.85[logo];[base][logo]overlay=W-w-40:40,format=yuv420p")
        if segs:
            vf += ",setpts=N/FRAME_RATE/TB"
        if ass:
            vf += f",subtitles=filename='{_filter_path(ass)}':fontsdir='{_filter_path(FONTS_DIR)}'"
    else:
        vf = video_filter(fmt, cx, ass, layout, duo)
    af = audio_filter(duration, fade, target, measured)
    if segs:
        af = f"aselect='{_select_expr(segs)}',asetpts=N/SR/TB," + af
    tmp = out.with_suffix(".tmp.mp4")
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
           "-ss", f"{start:.3f}", "-i", str(src), "-t", f"{end - start:.3f}",
           "-map", "0:v:0", "-map", "0:a:0?",
           "-vf", vf, "-af", af,
           *(["-fps_mode", "cfr", "-r", f"{cfr_fps:g}"] if cfr_fps else []),
           "-c:v", "libx264", "-preset", cfg.get("clips.x264_preset", "medium"),
           "-crf", str(cfg.get("clips.crf", 18)), "-profile:v", "high",
           "-c:a", "aac", "-b:a", str(cfg.get("clips.audio_bitrate", "160k")), "-ar", "48000",
           "-movflags", "+faststart", str(tmp)]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if ass:
        ass.unlink(missing_ok=True)
    if proc.returncode != 0:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"ffmpeg a échoué : {proc.stderr.strip()[-400:]}")
    tmp.replace(out)
    return layout if fmt == "vertical" else None


def cut_one(cfg: Config, db: DB, clip_id: int) -> Path:
    """Découpe un clip si son fichier est absent ou si ses bornes ont changé."""
    clip = db.clip(clip_id)
    video = db.video(clip["video_id"])
    cfg = cfg.for_format(video["format"])  # appelée aussi depuis l'interface (re-découpe)
    out = cfg.subdir("clips") / f"{clip['video_id']}_{clip_id}.mp4"
    sig = clip_signature(clip)
    owner = db.user(video["user_id"]) if video["user_id"] else db.user_by_email("admin")
    rsig = render_signature(cfg, owner)
    same_render = ("render_sig" not in clip.keys()) or (clip["render_sig"] or "") == rsig
    if clip["clip_path"] and Path(clip["clip_path"]).exists() and clip["cut_sig"] == sig and same_render:
        return Path(clip["clip_path"])
    log.info("[%s] Découpe du clip %d (%.0f s)…", clip["video_id"], clip_id, clip["end"] - clip["start"])
    words = None
    if cfg.get("format") in CAPTIONED_FORMATS and cfg.get("captions"):
        from .transcript import load_words
        try:
            words = load_words(db, clip["video_id"])
        except Exception:  # noqa: BLE001 — sans transcription, clip sans sous-titres
            words = None
    style = owner["caption_style"] if owner else None
    keys = clip.keys()
    layout = cut_clip(cfg, Path(video["file_path"]), out, clip["start"], clip["end"], words, style,
                      text_settings(clip), cfr_fps=_source_cfr(video), hook=hook_text(clip),
                      caption_opts=clip_caption_opts(owner, clip),
                      framing=clip["framing"] if "framing" in keys else None,
                      frame_x=clip["frame_x"] if "frame_x" in keys else None,
                      trim=owner_trim(owner), logo=owner_logo(cfg, owner))
    db.update_clip(clip_id, clip_path=str(out), cut_sig=sig, compact=0, layout=layout, render_sig=rsig)
    return out


def render_signature(cfg: Config, owner) -> str:
    """Réglages du compte qui changent l'image ou le son (rythme, logo). Vide = réglages par défaut :
    les clips existants ne sont pas re-découpés. Un changement s'applique au prochain clip découpé ou modifié."""
    parts = []
    trim = owner_trim(owner)
    if trim != "aucun":
        parts.append(f"t{trim}")
    logo = owner_logo(cfg, owner)
    if logo:
        parts.append(f"l{int(logo.stat().st_mtime)}")
    return "|".join(parts)


def owner_trim(owner) -> str:
    """Rythme choisi par le propriétaire du clip (Compte → Rythme) ; « aucun » par défaut."""
    keys = owner.keys() if owner is not None and hasattr(owner, "keys") else ()
    mode = owner["trim_mode"] if "trim_mode" in keys else None
    return mode if mode in TRIM_MODES else "aucun"


def owner_logo(cfg: Config, owner) -> Path | None:
    """Logo du client incrusté en haut à droite de ses clips (Compte → Mon logo), s'il en a envoyé un."""
    if owner is None:
        return None
    path = cfg.subdir("logos") / f"{owner['id']}.png"
    return path if path.exists() else None


def _color(name: str | None) -> str | None:
    return captions.COLORS.get(name or "style")


def _scale(name: str | None) -> float:
    return captions.SIZES.get(name or "normal", 1.0)


def clip_caption_opts(owner, clip) -> dict:
    """Réglages des sous-titres du compte, avec les corrections propres à ce clip en premier."""
    opts = captions.options(owner)
    keys = clip.keys() if hasattr(clip, "keys") else ()
    own = captions.parse_dictionary(clip["word_fix"] or "") if "word_fix" in keys else []
    if own:
        opts = {**opts, "fixes": own + [f for f in opts["fixes"] if f[0] not in {a for a, _ in own}]}
    return opts


def clip_words(db: DB, clip) -> list:
    """Mots des sous-titres d'un clip, corrigés selon le dictionnaire et les réglages du propriétaire."""
    from .transcript import load_words

    video = db.video(clip["video_id"])
    owner = db.user(video["user_id"]) if video["user_id"] else db.user_by_email("admin")
    opts = clip_caption_opts(owner, clip)
    words = load_words(db, clip["video_id"])
    return captions.apply_fixes(words, opts["fixes"], opts["mask"])


def _source_cfr(video) -> float | None:
    """Fréquence constante à imposer, d'après le contrôle d'import enregistré dans les métadonnées."""
    import json

    try:
        media = (json.loads(video["meta_json"] or "{}") or {}).get("media") or {}
        return float(media["cfr_fps"]) if media.get("cfr_fps") else None
    except (ValueError, TypeError, KeyError):
        return None


def cut_video(cfg: Config, db: DB, video_id: str) -> None:
    """Étape « découpe » : tous les clips retenus d'une vidéo."""
    clips = db.clips(video_id, ["candidat", "valide"])
    for c in clips:
        cut_one(cfg, db, c["id"])
    db.update_video(video_id, status="decoupee", error=None)
    log.info("[%s] %d clip(s) découpé(s)", video_id, len(clips))


def compact_file(path: Path, crf: int = 22, min_gain: float = 0.15) -> int:
    """Recompresse un clip déjà fait (x264 `crf`, preset slow, AAC 128k) et ne garde le résultat que s'il
    pèse au moins `min_gain` de moins. Dates du fichier conservées (durées de vie, version 9:16).
    Renvoie les octets gagnés (0 si rien n'a changé)."""
    import os

    st = path.stat()
    tmp = path.with_suffix(".compact.mp4")
    proc = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(path),
                           "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "libx264", "-preset", "slow",
                           "-crf", str(crf), "-profile:v", "high", "-pix_fmt", "yuv420p",
                           "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(tmp)],
                          capture_output=True, text=True)
    if proc.returncode != 0 or not tmp.exists():
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"ffmpeg a échoué : {proc.stderr.strip()[-300:]}")
    gain = st.st_size - tmp.stat().st_size
    if gain < st.st_size * min_gain:
        tmp.unlink()
        return 0
    tmp.replace(path)
    os.utime(path, (st.st_atime, st.st_mtime))
    return gain
