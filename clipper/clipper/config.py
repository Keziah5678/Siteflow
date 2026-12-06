"""Chargement de config.yaml (réglages) et de .env (clés)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv


class ConfigError(Exception):
    """Configuration absente ou invalide."""


class Config:
    """Accès aux réglages par chemin pointé : cfg.get("selection.model")."""

    def __init__(self, data: dict[str, Any], root: Path):
        self.data = data
        self.root = root  # dossier qui contient config.yaml

    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self.data
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def require(self, dotted: str) -> Any:
        value = self.get(dotted)
        if value is None:
            raise ConfigError(f"Réglage manquant dans config.yaml : {dotted}")
        return value

    # --- Chemins -----------------------------------------------------------
    @property
    def data_dir(self) -> Path:
        path = Path(self.get("paths.data_dir", "data"))
        return path if path.is_absolute() else self.root / path

    @property
    def prompts_dir(self) -> Path:
        path = Path(self.get("paths.prompts_dir", "prompts"))
        return path if path.is_absolute() else self.root / path

    def subdir(self, name: str) -> Path:
        """Sous-dossier de data/ (créé au besoin)."""
        path = self.data_dir / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def db_path(self) -> Path:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        return self.data_dir / "clipper.db"

    # --- Secrets -----------------------------------------------------------
    @staticmethod
    def secret(name: str) -> str:
        value = os.environ.get(name, "").strip()
        if not value:
            raise ConfigError(f"Clé absente : renseigne {name} dans le fichier .env")
        return value


def load_config(path: str | Path | None = None) -> Config:
    """Charge config.yaml (chemin donné, $CLIPPER_CONFIG, ou ./config.yaml) et le .env voisin."""
    path = Path(path or os.environ.get("CLIPPER_CONFIG", "config.yaml")).resolve()
    if not path.exists():
        raise ConfigError(f"Fichier de configuration introuvable : {path}")
    load_dotenv(path.parent / ".env")
    # Une ligne « CLE= » vide dans .env ne doit pas masquer d'autres sources d'identifiants.
    for name in ("ANTHROPIC_API_KEY", "DEEPGRAM_API_KEY"):
        if name in os.environ and not os.environ[name].strip():
            del os.environ[name]
    with path.open(encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    return Config(data, path.parent)
