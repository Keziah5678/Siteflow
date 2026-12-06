@echo off
chcp 65001 >nul
rem Installation de Clipper sous Windows : double-cliquez sur ce fichier (une seule fois).
cd /d "%~dp0"
echo === Installation de Clipper ===
where py >nul 2>nul
if errorlevel 1 (
  echo Python 3.11 ou plus recent est necessaire : installation via winget...
  winget install -e --id Python.Python.3.12 || (echo Installez Python depuis https://www.python.org/downloads/ puis relancez. & pause & exit /b 1)
)
where ffmpeg >nul 2>nul
if errorlevel 1 (
  echo Installation de ffmpeg via winget...
  winget install -e --id Gyan.FFmpeg || (echo Installez ffmpeg puis relancez. & pause & exit /b 1)
  echo Fermez cette fenetre et relancez ce fichier pour que ffmpeg soit pris en compte.
  pause & exit /b 0
)
py -3 -m venv .venv || (pause & exit /b 1)
.venv\Scripts\python -m pip install --quiet --upgrade pip
echo Installation des composants de Clipper (quelques minutes)...
.venv\Scripts\python -m pip install --quiet -e . || (echo Echec de l'installation. & pause & exit /b 1)
if not exist .env copy .env.example .env >nul
echo.
echo Installation terminee. Double-cliquez sur "Clipper.bat" pour ouvrir l'outil, puis allez dans "Reglages".
pause
