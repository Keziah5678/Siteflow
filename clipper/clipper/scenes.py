"""Photos de la page d'accueil : l'administrateur peut remplacer les images fournies par les siennes.

Chaque emplacement a une version large (ordinateur) et une version réduite (téléphone).
Les fichiers envoyés vivent dans data/scenes ; sans fichier, on sert l'image fournie dans static/img.
"""
from __future__ import annotations

import io
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

SLOTS = {
    "ouverture": "Appel final (bas de la page)",
    "importer": "Chapitre 01 · Importez",
    "ia": "Chapitre 02 · L'IA écoute",
    "publier": "Chapitre 03 · Publiez",
    "clip4": "Aperçu · 4ᵉ clip",
}
MAX_BYTES = 20 * 1024 * 1024
SIZES = {"": 2000, "-m": 1000}  # largeur maximale de chaque version


class SceneError(ValueError):
    pass


def folder(cfg) -> Path:
    return cfg.data_dir / "scenes"


def custom_path(cfg, slot: str, variant: str = "") -> Path:
    return folder(cfg) / f"{slot}{variant}.jpg"


def save(cfg, slot: str, data: bytes) -> None:
    if slot not in SLOTS:
        raise SceneError("Emplacement inconnu")
    if not data:
        raise SceneError("Aucune image reçue")
    if len(data) > MAX_BYTES:
        raise SceneError("Image trop lourde (20 Mo maximum)")
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except (UnidentifiedImageError, OSError):
        raise SceneError("Ce fichier n'est pas une image (JPEG, PNG ou WebP)") from None
    img = ImageOps.exif_transpose(img).convert("RGB")
    if img.width < 800 or img.height < 450:
        raise SceneError("Image trop petite : il faut au moins 800 × 450 pixels")
    folder(cfg).mkdir(parents=True, exist_ok=True)
    for variant, width in SIZES.items():
        out = img.copy()
        if out.width > width:
            out = out.resize((width, round(out.height * width / out.width)), Image.LANCZOS)
        if variant == "-m":  # téléphone : cadrage vertical centré (9:16) si l'image est en paysage
            ratio = 9 / 16
            if out.width / out.height > ratio:
                w = round(out.height * ratio)
                left = (out.width - w) // 2
                out = out.crop((left, 0, left + w, out.height))
        out.save(custom_path(cfg, slot, variant), "JPEG", quality=84, optimize=True, progressive=True)


def remove(cfg, slot: str) -> None:
    if slot not in SLOTS:
        raise SceneError("Emplacement inconnu")
    for variant in SIZES:
        custom_path(cfg, slot, variant).unlink(missing_ok=True)


def url(cfg, slot: str, variant: str = "") -> str:
    """Adresse de l'image à afficher (la photo envoyée si elle existe, sinon l'image fournie)."""
    p = custom_path(cfg, slot, variant)
    if p.exists():
        return f"/scene/{slot}{variant}.jpg?v={int(p.stat().st_mtime)}"
    return f"/static/img/scene-{slot}{variant}.jpg"


def state(cfg) -> list[dict]:
    return [{"slot": s, "label": label, "custom": custom_path(cfg, s).exists(), "url": url(cfg, s, "-m")}
            for s, label in SLOTS.items()]
