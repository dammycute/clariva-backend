@echo off
rem Double-click to start the exam hub. Keep the window that opens running during exams.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start-hub.ps1" %*
