"""Interface en ligne de commande : clipper add | run | review | publish | status | stats."""

from __future__ import annotations

import sys
from typing import Optional

import typer

from .config import Config, ConfigError, load_config
from .db import DB
from .log import get_logger, setup_logging
from .transcript import fmt_ts

app = typer.Typer(add_completion=False, no_args_is_help=True,
                  help="Clipper : vidéos YouTube longues → clips de 2 à 5 minutes.")
log = get_logger("cli")

_state: dict[str, object] = {}


@app.callback()
def main(config: str = typer.Option(None, "--config", "-c", help="Chemin de config.yaml"),
         verbose: bool = typer.Option(False, "--verbose", "-v", help="Logs détaillés")) -> None:
    try:
        cfg = load_config(config)
    except ConfigError as exc:
        typer.secho(f"Erreur : {exc}", fg="red", err=True)
        raise typer.Exit(2)
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    setup_logging(cfg.data_dir, verbose)
    _state["cfg"] = cfg
    _state["db"] = DB(cfg.db_path)


def _ctx() -> tuple[Config, DB]:
    return _state["cfg"], _state["db"]  # type: ignore[return-value]


def _fail(exc: Exception) -> None:
    typer.secho(f"Erreur : {exc}", fg="red", err=True)
    raise typer.Exit(1)


@app.command()
def add(urls: list[str] = typer.Argument(..., help="URL de vidéo, de playlist ou de chaîne")) -> None:
    """Ajoute des vidéos à traiter (les doublons sont ignorés)."""
    from .ingest import add_url

    cfg, db = _ctx()
    for url in urls:
        try:
            added, dupes, short = add_url(cfg, db, url)
        except ConfigError as exc:
            _fail(exc)
        except Exception as exc:  # noqa: BLE001 — une URL invalide ne bloque pas les suivantes
            log.error("URL impossible à lire : %s (%s)", url, exc)
            continue
        log.info("%s : %d ajoutée(s), %d déjà connue(s), %d trop courte(s)", url, added, dupes, short)


@app.command()
def run(video: Optional[str] = typer.Option(None, "--video", help="Ne traiter que cette vidéo"),
        force: bool = typer.Option(False, "--force", help="Réessayer aussi les vidéos en échec répété")) -> None:
    """Fait avancer toutes les vidéos dans le pipeline (reprend là où il s'était arrêté)."""
    from .pipeline import run as run_pipeline

    cfg, db = _ctx()
    try:
        done, failed, skipped = run_pipeline(cfg, db, only=video, force=force)
    except ConfigError as exc:
        _fail(exc)
    log.info("Terminé : %d vidéo(s) traitée(s), %d en échec, %d sautée(s)", done, failed, skipped)
    if failed:
        raise typer.Exit(1)


@app.command()
def status(video: Optional[str] = typer.Argument(None, help="Détail des clips d'une vidéo")) -> None:
    """État des vidéos, coût estimé par vidéo et cumul."""
    cfg, db = _ctx()
    costs = db.cost_by_video()
    if video:
        row = db.video(video)
        if not row:
            _fail(ConfigError(f"Vidéo inconnue : {video}"))
        typer.echo(f"{row['id']} — {row['title']}\nStatut : {row['status']}"
                   f"   Coût : {costs.get(video, 0):.3f} $")
        if row["error"]:
            typer.secho(f"Dernière erreur : {row['error']}", fg="red")
        for i, c in enumerate(db.clips(video), 1):
            dur = c["end"] - c["start"]
            typer.echo(f"\n{i:>2}. [{c['score']:>3}/100] {fmt_ts(c['start'])} → {fmt_ts(c['end'])}"
                       f"  ({dur / 60:.1f} min)  {c['status']}")
            typer.echo(f"    Sujet  : {c['topic']}")
            typer.echo(f"    Raison : {c['reason']}")
        return

    rows = db.videos()
    if not rows:
        typer.echo("Aucune vidéo. Commence par : clipper add URL")
        return
    typer.echo(f"{'VIDÉO':<12} {'STATUT':<13} {'DURÉE':>7} {'CLIPS':>5} {'COÛT':>8}  TITRE")
    for r in rows:
        n = len(db.clips(r["id"]))
        title = (r["title"] or "")[:50]
        line = (f"{r['id']:<12} {r['status']:<13} {fmt_ts(r['duration'] or 0):>7} {n:>5}"
                f" {costs.get(r['id'], 0):>7.3f}$  {title}")
        typer.secho(line, fg="red" if r["error"] else None)
        if r["error"]:
            typer.secho(f"{'':<12} ↳ {r['error'][:110]}", fg="red")
    typer.echo(f"\nCoût cumulé estimé : {db.total_cost():.3f} $")


def _later(phase: int) -> None:
    typer.echo(f"Disponible en phase {phase}.")
    sys.exit(0)


@app.command()
def review() -> None:
    """Ouvre l'interface locale de revue des clips."""
    _later(2)


@app.command()
def publish() -> None:
    """Programme les clips validés sur YouTube (en privé, date programmée)."""
    _later(3)


@app.command()
def stats() -> None:
    """Vues et durée moyenne de visionnage à 2 et 7 jours, export CSV."""
    _later(4)


if __name__ == "__main__":
    app()
