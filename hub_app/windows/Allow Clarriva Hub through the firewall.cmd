@echo off
rem Run once per laptop: lets phones and computers on the exam Wi-Fi reach Clarriva Hub. Windows asks to allow it.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0firewall-hub.ps1" %*
