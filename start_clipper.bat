@echo off
rem Double-click to start AfroPlay Clipper. Keep this window open while you use the app.
cd /d "%~dp0"
title AfroPlay Clipper
".venv\Scripts\python.exe" app.py
if errorlevel 1 pause
