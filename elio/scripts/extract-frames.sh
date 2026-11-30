#!/usr/bin/env bash
# Découpe une vidéo en images WebP pour le hero piloté par le scroll.
# Usage : ./scripts/extract-frames.sh ma-video.mp4 [images_par_seconde] [largeur]
#   ex. : ./scripts/extract-frames.sh hero.mp4 24 1920
# Résultat : frames/frame_0001.webp, frame_0002.webp, …
# Puis, dans index.html sur <section id="hero"> :
#   data-hero-source="frames" data-frames-count="<nombre affiché à la fin>"
set -euo pipefail

IN="${1:?Indique la vidéo source, ex. ./scripts/extract-frames.sh hero.mp4}"
FPS="${2:-24}"
WIDTH="${3:-1920}"
OUT="$(cd "$(dirname "$0")/.." && pwd)/frames"

command -v ffmpeg >/dev/null || { echo "ffmpeg est requis (brew install ffmpeg / apt install ffmpeg)"; exit 1; }

mkdir -p "$OUT"
rm -f "$OUT"/frame_*.webp

# -an : pas d'audio · scale : largeur fixe, hauteur paire · qualité 78 = bon compromis poids/netteté
ffmpeg -hide_banner -loglevel error -i "$IN" -an \
  -vf "fps=${FPS},scale=${WIDTH}:-2:flags=lanczos" \
  -c:v libwebp -quality 78 -compression_level 5 \
  "$OUT/frame_%04d.webp"

COUNT=$(ls "$OUT"/frame_*.webp | wc -l | tr -d ' ')
SIZE=$(du -sh "$OUT" | cut -f1)
echo "✔ $COUNT images extraites dans frames/ ($SIZE)"
echo "→ Dans index.html : data-hero-source=\"frames\" data-frames-count=\"$COUNT\""
