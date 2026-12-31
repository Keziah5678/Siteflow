"""Recadrage vertical plan par plan (lot 4 du dossier d'améliorations).

1. Changements de plan repérés par ffmpeg (`select='gt(scene,…)'`, gratuit, sans dépendance).
2. Visages cherchés (OpenCV Haar, déjà utilisé) sur environ 2 images par seconde, pas sur toutes.
3. Mise en page choisie pour le clip :
   - « visage » : cadre 4:5 sur la personne, recentré à chaque changement de plan (coupe franche,
     jamais de mouvement pendant un plan : pas de tremblement) ;
   - « duo » : deux personnes vues côte à côte la plupart du temps → écran partagé haut / bas ;
   - « flou » : pas assez de visages (jeu, écran, sport) ou détection incertaine → image entière sur
     fond flou (mieux que couper un visage) ;
   - « plein » : source déjà verticale.
Le client peut imposer son choix clip par clip (`clips.framing`, `clips.frame_x`).
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .log import get_logger

log = get_logger("cadrage")

LAYOUTS = ("auto", "visage", "flou", "duo")
LAYOUT_LABELS = {"auto": "Automatique", "visage": "Sur la personne", "flou": "Image entière",
                 "duo": "Deux personnes (haut / bas)"}
POSITIONS = {"gauche": 0.3, "centre": 0.5, "droite": 0.7}
SCENE_THRESHOLD = 0.35
MIN_SHOT_S = 1.5
SAMPLES_PER_S = 2.0
MAX_SAMPLES = 48
DEAD_ZONE = 0.06   # sous cet écart, le cadre ne bouge pas d'un plan à l'autre
DUO_GAP = 0.25     # deux visages séparés d'au moins un quart de la largeur


@dataclass
class Shot:
    start: float            # secondes depuis le début du clip
    end: float
    tried: int = 0
    centers: list[float] = field(default_factory=list)      # visage principal par image
    pairs: list[tuple[float, float]] = field(default_factory=list)  # (gauche, droite) quand 2 visages

    @property
    def found(self) -> float:
        return len(self.centers) / self.tried if self.tried else 0.0

    @property
    def center(self) -> float | None:
        if not self.centers:
            return None
        c = sorted(self.centers)
        return c[len(c) // 2]


def scene_cuts(src: Path, start: float, end: float, threshold: float = SCENE_THRESHOLD) -> list[float]:
    """Instants (depuis le début du clip) des changements de plan, en image réduite pour aller vite."""
    cmd = ["ffmpeg", "-hide_banner", "-nostats", "-ss", f"{start:.3f}", "-t", f"{end - start:.3f}", "-i", str(src),
           "-an", "-sn", "-vf", f"scale=320:-2,select='gt(scene,{threshold})',showinfo", "-f", "null", "-"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("Changements de plan non lus : %s", exc)
        return []
    times = [float(m) for m in re.findall(r"pts_time:([0-9.]+)", proc.stderr)]
    cuts: list[float] = []
    for t in times:
        if t >= MIN_SHOT_S and (not cuts or t - cuts[-1] >= MIN_SHOT_S) and end - start - t >= MIN_SHOT_S:
            cuts.append(round(t, 3))
    return cuts


def analyze(src: Path, start: float, end: float, cuts: list[float] | None = None) -> tuple[list[Shot], float]:
    """Plans du clip avec les visages vus dans chacun, et rapport largeur/hauteur de la source."""
    import cv2

    duration = end - start
    cuts = scene_cuts(src, start, end) if cuts is None else cuts
    bounds = [0.0, *cuts, duration]
    shots = [Shot(a, b) for a, b in zip(bounds, bounds[1:])]
    total = min(MAX_SAMPLES, max(len(shots) * 2, int(duration * SAMPLES_PER_S)))
    detector = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    cap = cv2.VideoCapture(str(src))
    aspect = 0.0
    try:
        for shot in shots:
            n = max(2, round(total * (shot.end - shot.start) / duration)) if duration else 2
            for i in range(n):
                t = start + shot.start + (shot.end - shot.start) * (i + 0.5) / n
                cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
                ok, img = cap.read()
                if not ok:
                    continue
                h, w = img.shape[:2]
                aspect = w / h if h else 0.0
                shot.tried += 1
                scale = 640 / w if w > 640 else 1.0
                gray = cv2.cvtColor(cv2.resize(img, None, fx=scale, fy=scale), cv2.COLOR_BGR2GRAY)
                faces = detector.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=6,
                                                  minSize=(gray.shape[1] // 20, gray.shape[1] // 20))
                if not len(faces):
                    continue
                gw = gray.shape[1]
                faces = sorted(faces, key=lambda f: f[2] * f[3], reverse=True)
                shot.centers.append((faces[0][0] + faces[0][2] / 2) / gw)
                if len(faces) >= 2 and faces[1][2] * faces[1][3] >= 0.4 * faces[0][2] * faces[0][3]:
                    a, b = sorted(((f[0] + f[2] / 2) / gw for f in faces[:2]))
                    if b - a >= DUO_GAP:
                        shot.pairs.append((a, b))
    finally:
        cap.release()
    return shots, aspect


@dataclass
class Plan:
    layout: str                       # visage, duo, flou, plein
    x: float | str = 0.5              # centre (0-1) ou expression ffmpeg en fonction de t
    duo: tuple[float, float] = (0.3, 0.7)
    shots: int = 1


def crop_expr(shots: list[Shot]) -> tuple[float | str, list[float]]:
    """Centre du cadre plan par plan : fixe dans un plan, coupe franche au changement de plan ;
    un plan sans visage garde le cadre du plan précédent (ou du suivant au début)."""
    centers = [s.center if s.found >= 0.34 else None for s in shots]
    known = [c for c in centers if c is not None]
    if not known:
        return 0.5, []
    filled: list[float] = []
    for c in centers:
        filled.append(c if c is not None else (filled[-1] if filled else known[0]))
    steps: list[tuple[float, float]] = []  # (début du plan, centre)
    for shot, c in zip(shots, filled):
        if steps and abs(c - steps[-1][1]) < DEAD_ZONE:
            continue
        steps.append((shot.start, round(c, 4)))
    if len(steps) == 1:
        return steps[0][1], [steps[0][1]]
    expr = f"{steps[-1][1]:.4f}"
    for (t_next, _), (_, c) in zip(reversed(steps[1:]), reversed(steps[:-1])):
        expr = f"if(lt(t,{t_next:.3f}),{c:.4f},{expr})"
    return expr, [c for _, c in steps]


def choose(shots: list[Shot], aspect: float) -> Plan:
    """Mise en page automatique d'un clip à partir de ses plans."""
    if aspect and aspect < 0.8:
        return Plan("plein", 0.5, shots=len(shots))
    tried = sum(s.tried for s in shots)
    seen = sum(len(s.centers) for s in shots)
    if not tried or seen / tried < 0.5:
        return Plan("flou", 0.5, shots=len(shots))   # incertain : image entière plutôt qu'un visage coupé
    pairs = [p for s in shots for p in s.pairs]
    if len(pairs) >= 0.5 * seen:
        left = sorted(p[0] for p in pairs)[len(pairs) // 2]
        right = sorted(p[1] for p in pairs)[len(pairs) // 2]
        return Plan("duo", 0.5, (round(left, 4), round(right, 4)), shots=len(shots))
    x, _ = crop_expr(shots)
    return Plan("visage", x, shots=len(shots))


def plan_for(src: Path, start: float, end: float, forced: str | None = None, frame_x: float | None = None) -> Plan:
    """Cadrage d'un clip vertical : choix du client s'il y en a un, sinon automatique."""
    try:
        shots, aspect = analyze(src, start, end)
    except Exception as exc:  # noqa: BLE001 — en cas de doute, image entière
        log.warning("Cadrage automatique impossible, image entière : %s", exc)
        return Plan("flou")
    auto = choose(shots, aspect)
    if forced in (None, "", "auto") and frame_x is None:
        return auto
    if auto.layout == "plein":
        return auto  # source verticale : rien à recadrer
    layout = forced if forced in ("visage", "flou", "duo") else (auto.layout if auto.layout != "flou" else "visage")
    if layout == "visage":
        x = frame_x if frame_x is not None else (auto.x if auto.layout == "visage" else crop_expr(shots)[0])
        return Plan("visage", x, shots=len(shots))
    if layout == "duo":
        return Plan("duo", 0.5, auto.duo, shots=len(shots))
    return Plan("flou", shots=len(shots))
