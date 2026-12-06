@echo off
chcp 65001 >nul
rem Ouvre Clipper dans votre navigateur. Gardez cette fenêtre ouverte pendant l'utilisation.
cd /d "%~dp0"
if not exist .venv\Scripts\clipper.exe (
  echo Clipper n'est pas encore installe : double-cliquez d'abord sur "Installer Clipper.bat".
  pause & exit /b 1
)
echo Clipper s'ouvre dans votre navigateur. Fermez cette fenetre pour arreter Clipper.
.venv\Scripts\clipper.exe review
