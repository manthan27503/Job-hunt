@echo off
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
"%~dp0.venv\Scripts\python.exe" -u "%~dp0tools\sync_server.py" %*
