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

    # Réglages modifiés depuis l'interface (page Réglages) : data/overrides.yaml.
    # Ils priment sur config.yaml et survivent aux mises à jour du serveur.
    @property
    def overrides_path(self) -> Path:
        return self.data_dir / "overrides.yaml"

    def apply_overrides(self) -> None:
        if self.overrides_path.exists():
            extra = yaml.safe_load(self.overrides_path.read_text(encoding="utf-8")) or {}
            _deep_merge(self.data, extra)

    def save_override(self, dotted: str, value: Any) -> None:
        current: dict = {}
        if self.overrides_path.exists():
            current = yaml.safe_load(self.overrides_path.read_text(encoding="utf-8")) or {}
        node = current
        parts = dotted.split(".")
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = value
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.overrides_path.write_text(yaml.safe_dump(current, allow_unicode=True), encoding="utf-8")
        _deep_merge(self.data, current)

    def for_format(self, fmt: str | None) -> "Config":
        """Copie des réglages adaptée au format d'une vidéo (section `formats` de config.yaml)."""
        import copy

        extra = (self.data.get("formats") or {}).get(fmt or "horizontal")
        if not extra:
            return self
        data = copy.deepcopy(self.data)
        _deep_merge(data, {k: v for k, v in extra.items() if k != "label"})
        data["format"] = fmt
        return Config(data, self.root)

    @property
    def env_path(self) -> Path:
        """Fichier .env modifiable par l'interface : dans data/ en mode serveur (disque persistant)."""
        if os.environ.get("CLIPPER_SERVER"):
            return self.data_dir / ".env"
        return self.root / ".env"

    @property
    def server_mode(self) -> bool:
        return bool(os.environ.get("CLIPPER_SERVER"))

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
        # CLIPPER_DATA_DIR : disque persistant du serveur (ex. /data sur Railway).
        path = Path(os.environ.get("CLIPPER_DATA_DIR") or self.get("paths.data_dir", "data"))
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
    _drop_empty()
    with path.open(encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    cfg = Config(data, path.parent)
    # En mode serveur, les clés saisies dans l'interface sont dans data/.env.
    if cfg.env_path != path.parent / ".env":
        load_dotenv(cfg.env_path)
        _drop_empty()
    cfg.apply_overrides()
    return cfg


def _drop_empty() -> None:
    for name in ("ANTHROPIC_API_KEY", "DEEPGRAM_API_KEY"):
        if name in os.environ and not os.environ[name].strip():
            del os.environ[name]


def _deep_merge(base: dict, extra: dict) -> None:
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _deep_merge(base[key], value)
        else:
            base[key] = value
