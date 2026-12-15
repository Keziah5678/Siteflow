"""Journalisation en français : console + fichier data/clipper.log."""

from __future__ import annotations

import logging
import logging.handlers
from pathlib import Path

FORMAT = "%(asctime)s  %(levelname)-7s %(message)s"
NIVEAUX = {"DEBUG": "DÉBOGAGE", "INFO": "INFO", "WARNING": "ALERTE", "ERROR": "ERREUR"}


class _FrenchLevels(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        record.levelname = NIVEAUX.get(record.levelname, record.levelname)
        return super().format(record)


def setup_logging(log_dir: Path, verbose: bool = False) -> None:
    root = logging.getLogger("clipper")
    if root.handlers:
        return
    root.setLevel(logging.DEBUG)
    console = logging.StreamHandler()
    console.setLevel(logging.DEBUG if verbose else logging.INFO)
    console.setFormatter(_FrenchLevels(FORMAT, "%H:%M:%S"))
    # Journal tournant : 5 Mo par fichier, 3 anciens gardés (le disque est petit).
    fichier = logging.handlers.RotatingFileHandler(
        log_dir / "clipper.log", maxBytes=5_000_000, backupCount=3, encoding="utf-8")
    fichier.setLevel(logging.DEBUG)
    fichier.setFormatter(_FrenchLevels(FORMAT, "%Y-%m-%d %H:%M:%S"))
    root.addHandler(console)
    root.addHandler(fichier)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(f"clipper.{name}")
