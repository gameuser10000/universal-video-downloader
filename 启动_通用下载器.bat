@echo off
title Universal Video Downloader
set PY=C:\Users\25034\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe
cd /d "%~dp0"
"%PY%" gui.py
if errorlevel 1 pause
