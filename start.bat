@echo off
rem Double-click to start StoryCloud on Windows (runs run.ps1). Needs Docker Desktop running.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0run.ps1" start
echo.
pause
