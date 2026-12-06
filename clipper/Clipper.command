#!/bin/bash
# Ouvre Clipper dans votre navigateur. Gardez cette fenêtre ouverte pendant l'utilisation.
cd "$(dirname "$0")" || exit 1
if [ ! -x .venv/bin/clipper ]; then
  echo "Clipper n'est pas encore installé : double-cliquez d'abord sur « Installer Clipper.command »."
  read -r -p "Appuyez sur Entrée pour fermer."; exit 1
fi
echo "Clipper s'ouvre dans votre navigateur. Fermez cette fenêtre pour arrêter Clipper."
.venv/bin/clipper review
