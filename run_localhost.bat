@echo off
setlocal
cd /d "%~dp0"
echo Starting CS2 Duel Win Prob Estimate Dashboard on http://127.0.0.1:8765 ...
".venv\Scripts\python.exe" -m cs2_duel_front %*
