@echo off
rem Run Retriva from source on Windows (right-click > Run as administrator for disk access)
cd /d "%~dp0"
python -m retriva %*
