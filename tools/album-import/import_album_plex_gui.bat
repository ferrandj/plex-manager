@echo off
chcp 65001 >nul
REM Interface d'import d'album : double-cliquer pour ouvrir la fenetre,
REM ou glisser-deposer un .zip sur ce fichier pour l'ouvrir deja charge.
cd /d "%~dp0"
if "%~1"=="" (
    py -3 "%~dp0import_album_plex_gui.py" 2>nul || python "%~dp0import_album_plex_gui.py"
) else (
    py -3 "%~dp0import_album_plex_gui.py" "%~1" 2>nul || python "%~dp0import_album_plex_gui.py" "%~1"
)
