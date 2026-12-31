"""Banc d'essai de Clipper (section 11 du dossier d'améliorations).

Mettre 5 extraits AUTORISÉS dans `tests/videos/` (non versionné) : une personne, deux personnes,
trois personnes, jeu avec webcam, vidéo de téléphone. Puis, depuis le dossier clipper :

    . .venv/bin/activate
    python tools/banc_essai.py              # format vertical
    python tools/banc_essai.py --format paysage

Chaque vidéo passe par tout le pipeline (vraies clés Deepgram et Claude du fichier .env : cela coûte
quelques centimes par vidéo) dans un dossier de données séparé, `banc_essai/<date>/`, qui ne touche pas
aux vraies données. Le résultat va dans `banc_essai/<date>/rapport.csv` :

- durée de traitement par heure de vidéo ;
- clips produits, cadrage choisi pour chacun ;
- décalage des sous-titres (écart entre le début d'un groupe de sous-titres et celui de son premier mot) ;
- visages coupés : part des visages vus hors du cadre retenu (cadrage « visage » seulement) ;
- coût IA ($) ;
- colonne « publiable sans retouche » laissée vide, à remplir en regardant les clips.
"""

from __future__ import annotations

import argparse
import csv
import json
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import yaml  # noqa: E402

from clipper import cut, framing, ingest, pipeline  # noqa: E402
from clipper.config import load_config  # noqa: E402
from clipper.db import DB  # noqa: E402
from clipper.transcript import load_words  # noqa: E402

VIDEOS = ROOT / "tests" / "videos"
OUT_BASE = ROOT / "banc_essai"
EXTS = (".mp4", ".mov", ".mkv", ".webm", ".m4v")


def bench_config(out: Path):
    data = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    data["paths"] = {"data_dir": str(out / "data"), "prompts_dir": str(ROOT / "prompts")}
    data["analytics"] = {"posthog_key": ""}
    cfg_path = out / "config.yaml"
    cfg_path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    env = ROOT / ".env"
    if env.exists():
        shutil.copy(env, out / ".env")
    return load_config(cfg_path)


def caption_drift(db: DB, clip) -> float | None:
    """Écart moyen (s) entre le début d'un groupe de sous-titres et celui de son premier mot."""
    try:
        words = load_words(db, clip["video_id"])
    except RuntimeError:
        return None
    groups = cut.caption_groups(words, clip["start"], clip["end"], with_words=True)
    if not groups:
        return None
    return round(sum(abs(g[0] - g[3][0][0]) for g in groups) / len(groups), 3)


def faces_cut(src: Path, clip) -> float | None:
    """Part des visages vus dont le centre tombe hors du cadre 4:5 retenu (0 = aucun visage coupé)."""
    if (clip["layout"] or "") != "visage":
        return None
    shots, aspect = framing.analyze(src, clip["start"], clip["end"])
    if not aspect:
        return None
    plan = framing.choose(shots, aspect)
    half = (0.4 / aspect) / 2  # demi-largeur du cadre 4:5 en part de la largeur de la source
    outside = total = 0
    for s in shots:
        x = plan.x if isinstance(plan.x, float) else (s.center or 0.5)
        for c in s.centers:
            total += 1
            outside += abs(c - x) > half
    return round(outside / total, 3) if total else None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Banc d'essai de Clipper")
    ap.add_argument("--format", default="vertical", choices=["vertical", "paysage", "horizontal"])
    args = ap.parse_args(argv)
    files = sorted(p for p in VIDEOS.glob("*") if p.suffix.lower() in EXTS)
    if not files:
        print(f"Aucune vidéo dans {VIDEOS} : ajoutez 5 extraits autorisés (voir l'en-tête du script).")
        return 1
    out = OUT_BASE / datetime.now().strftime("%Y-%m-%d_%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    cfg = bench_config(out)
    Path(cfg.data_dir).mkdir(parents=True, exist_ok=True)
    db = DB(Path(cfg.data_dir) / "clipper.db")
    rows = []
    for f in files:
        print(f"→ {f.name}…", flush=True)
        work = out / "entree" / f.name
        work.parent.mkdir(exist_ok=True)
        shutil.copy(f, work)
        t0 = time.time()
        try:
            vid = ingest.register_file(cfg, db, work, f.name, fmt=args.format)
            ok = pipeline.process_video(cfg.for_format(args.format), db, vid)
        except Exception as exc:  # noqa: BLE001 — on note et on passe à la suivante
            rows.append({"video": f.name, "erreur": str(exc)[:200]})
            continue
        spent = time.time() - t0
        v = db.video(vid)
        hours = (v["duration"] or 0) / 3600 or 1e-9
        cost = db.conn.execute("SELECT COALESCE(SUM(amount_usd), 0) FROM costs WHERE video_id=?", (vid,)).fetchone()[0]
        clips = [c for c in db.clips(vid) if c["status"] not in ("hors_duree",)]
        src = Path(v["file_path"])
        drifts = [d for d in (caption_drift(db, c) for c in clips) if d is not None]
        cuts = [x for x in (faces_cut(src, c) for c in clips) if x is not None]
        rows.append({
            "video": f.name, "fini": ok, "duree_video_min": round((v["duration"] or 0) / 60, 1),
            "traitement_min": round(spent / 60, 1), "min_par_heure_de_video": round(spent / 60 / hours, 1),
            "clips": len(clips), "cadrages": " ".join(sorted({c["layout"] or "-" for c in clips})),
            "decalage_sous_titres_s": round(sum(drifts) / len(drifts), 3) if drifts else "",
            "visages_coupes": round(sum(cuts) / len(cuts), 3) if cuts else "",
            "cout_ia_usd": round(cost, 3), "etapes": v["timings"] or "",
            "publiable_sans_retouche": "", "erreur": v["error"] or "",
        })
        print(f"   {len(clips)} clip(s), {rows[-1]['traitement_min']} min, {rows[-1]['cout_ia_usd']} $", flush=True)
    report = out / "rapport.csv"
    keys = list(dict.fromkeys(k for r in rows for k in r))
    with report.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=keys, delimiter=";")
        w.writeheader()
        w.writerows(rows)
    print(f"Rapport : {report}\nClips : {cfg.subdir('clips')}")
    print(json.dumps(rows, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
