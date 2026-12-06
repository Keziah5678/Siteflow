#!/bin/bash
# Installation de Clipper sur macOS : double-cliquez sur ce fichier (une seule fois).
cd "$(dirname "$0")" || exit 1
echo "=== Installation de Clipper ==="

pause() { read -r -p "Appuyez sur Entrée pour fermer cette fenêtre."; }

# 1. Python 3.11 ou plus récent
PY=""
for cand in python3.13 python3.12 python3.11 python3; do
  if command -v "$cand" >/dev/null 2>&1 && "$cand" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
    PY="$cand"; break
  fi
done
if [ -z "$PY" ] && command -v brew >/dev/null 2>&1; then
  echo "Installation de Python avec Homebrew…"
  brew install python@3.12 && PY="$(brew --prefix)/bin/python3.12"
fi
if [ -z "$PY" ]; then
  echo "Python 3.11 ou plus récent est nécessaire. La page de téléchargement va s'ouvrir :"
  echo "installez Python, puis double-cliquez à nouveau sur ce fichier."
  open "https://www.python.org/downloads/"
  pause; exit 1
fi
echo "Python : $($PY --version)"

# 2. ffmpeg (découpe vidéo)
if ! command -v ffmpeg >/dev/null 2>&1; then
  if command -v brew >/dev/null 2>&1; then
    echo "Installation de ffmpeg avec Homebrew…"
    brew install ffmpeg || { pause; exit 1; }
  else
    echo "ffmpeg est nécessaire. Installez d'abord Homebrew (la page va s'ouvrir : copiez la commande"
    echo "indiquée dans le Terminal), puis double-cliquez à nouveau sur ce fichier."
    open "https://brew.sh/fr/"
    pause; exit 1
  fi
fi

# 3. Clipper et ses dépendances
"$PY" -m venv .venv || { pause; exit 1; }
.venv/bin/pip install --quiet --upgrade pip
echo "Installation des composants de Clipper (quelques minutes)…"
.venv/bin/pip install --quiet -e . || { echo "Échec de l'installation."; pause; exit 1; }
[ -f .env ] || cp .env.example .env

echo ""
echo "✅ Installation terminée."
echo "Double-cliquez sur « Clipper.command » pour ouvrir l'outil, puis allez dans « Réglages »."
pause
