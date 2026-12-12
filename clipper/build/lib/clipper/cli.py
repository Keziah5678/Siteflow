"""Interface en ligne de commande : clipper add | run | review | publish | status | stats."""

from __future__ import annotations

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
            if c["reject_reason"]:
                typer.echo(f"    Rejeté : {c['reject_reason']}")
            if c["title"]:
                typer.echo(f"    Titre  : {c['title']}")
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
    from .quota import summary

    typer.echo(f"\nCoût cumulé estimé : {db.total_cost():.3f} $")
    typer.echo(summary(cfg, db))
    queued = len(db.clips_by_status(["valide"]))
    if queued:
        typer.echo(f"File de publication : {queued} clip(s) validé(s) en attente (clipper publish)")


@app.command()
def review(port: int = typer.Option(8765, help="Port local de l'interface"),
           no_browser: bool = typer.Option(False, "--no-browser", help="Ne pas ouvrir le navigateur")) -> None:
    """Ouvre l'interface web locale : ajout d'URL, revue des clips, publication, résultats."""
    import threading
    import webbrowser

    import uvicorn

    from .web.app import create_app

    cfg, _db = _ctx()
    url = f"http://127.0.0.1:{port}"
    log.info("Interface Clipper sur %s (Ctrl+C pour arrêter)", url)
    if not no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    uvicorn.run(create_app(cfg), host="127.0.0.1", port=port, log_level="warning")


@app.command()
def serve(host: str = typer.Option("0.0.0.0", help="Adresse d'écoute"),
          port: int = typer.Option(None, help="Port (défaut : $PORT ou 8000)")) -> None:
    """Mode serveur en ligne : interface protégée par mot de passe + travaux automatiques chaque heure."""
    import os

    import uvicorn

    from .web.app import create_app

    cfg, _db = _ctx()
    if not os.environ.get("CLIPPER_PASSWORD"):
        _fail(ConfigError("Définissez la variable CLIPPER_PASSWORD (mot de passe de l'interface) avant de démarrer"))
    port = port or int(os.environ.get("PORT", 8000))
    log.info("Serveur Clipper sur le port %d (données : %s)", port, cfg.data_dir)
    from .selftest import start_if_requested

    start_if_requested(cfg)
    uvicorn.run(create_app(cfg), host=host, port=port, log_level="warning",
                proxy_headers=True, forwarded_allow_ips="*")


@app.command()
def publish(limit: Optional[int] = typer.Option(None, help="Nombre maximum de clips à envoyer")) -> None:
    """Envoie les clips validés sur YouTube, en privé avec date programmée, dans la limite du quota."""
    from .publish import publish as do_publish

    cfg, db = _ctx()
    try:
        do_publish(cfg, db, limit=limit)
    except ConfigError as exc:
        _fail(exc)


@app.command()
def stats(csv_path: Optional[str] = typer.Option(None, "--csv", help="Chemin du CSV (défaut : data/stats.csv)")) -> None:
    """Relève vues et durée moyenne à 2 et 7 jours, puis exporte le CSV."""
    from pathlib import Path

    from .stats import export_csv, update

    cfg, db = _ctx()
    try:
        update(cfg, db)
    except ConfigError as exc:
        _fail(exc)
    path = export_csv(db, Path(csv_path) if csv_path else cfg.data_dir / "stats.csv")
    rows = db.all_stats()
    for r in rows:
        avg = f"{r['avg_view_s']:.0f} s" if r["avg_view_s"] is not None else "en attente"
        typer.echo(f"J+{r['day_n']}  {r['views'] if r['views'] is not None else '—':>7} vues  {avg:>10}"
                   f"  [{r['score']}] {r['title']}")
    log.info("CSV exporté : %s (%d ligne(s))", path, len(rows))


if __name__ == "__main__":
    app()
