@echo off
cd /d "%~dp0"
where python >nul 2>nul
if %errorlevel%==0 (
    python youtube_mp3.py %*
) else (
    py youtube_mp3.py %*
)
if errorlevel 1 pause
