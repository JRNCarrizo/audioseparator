@echo off
cd /d "%~dp0"

if not exist ".venv\Scripts\pythonw.exe" (
    echo Primero ejecuta INSTALAR.bat en esta misma carpeta.
    echo.
    pause
    exit /b 1
)

start "" ".venv\Scripts\pythonw.exe" gui.py
