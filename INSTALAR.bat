@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Separador de pistas - instalacion

echo.
echo  ============================================
echo    Separador de pistas - primera instalacion
echo  ============================================
echo.
echo  Requiere Python 3.12 y conexion a Internet
echo  ^(descarga PyTorch y Demucs, puede tardar 10-20 min^).
echo  Opcional: FFmpeg via winget ^(mejor para MP3/M4A en la pestaña Mezcla^).
echo.

where py >nul 2>&1
if errorlevel 1 (
    echo [ERROR] No se encuentra el lanzador "py".
    echo Instala Python 3.12 desde: https://www.python.org/downloads/
    echo Durante la instalacion activa "Add python.exe to PATH".
    echo.
    pause
    exit /b 1
)

py -3.12 --version >nul 2>&1
if errorlevel 1 (
    echo [ERROR] No esta instalado Python 3.12.
    echo Descarga Python 3.12.x desde: https://www.python.org/downloads/windows/
    echo Marca "Add python.exe to PATH" y vuelve a ejecutar este archivo.
    echo.
    pause
    exit /b 1
)

echo Creando entorno en esta carpeta...
py -3.12 -m venv .venv
if errorlevel 1 (
    echo [ERROR] No se pudo crear la carpeta .venv
    pause
    exit /b 1
)

call "%~dp0.venv\Scripts\activate.bat"
python -m pip install --upgrade pip
pip install -r "%~dp0requirements.txt"
if errorlevel 1 (
    echo.
    echo [ERROR] Fallo la instalacion de paquetes.
    pause
    exit /b 1
)

echo.
echo --------------------------------------------
echo   FFmpeg ^(opcional, recomendado^)
echo --------------------------------------------
where winget >nul 2>&1
if errorlevel 1 (
    echo [AVISO] No se encuentra winget en el PATH.
    echo Si queres FFmpeg para mas formatos de audio, instala App Installer ^(Microsoft Store^)
    echo o ejecuta manualmente: winget install --id Gyan.FFmpeg -e
) else (
    echo Intentando: winget install --id Gyan.FFmpeg -e
    echo Si pide permisos de administrador, acepta o ejecuta este BAT como administrador.
    winget install --id Gyan.FFmpeg -e --accept-package-agreements --accept-source-agreements
    if errorlevel 1 (
        echo [AVISO] FFmpeg no se instalo con winget ^(puede que ya este instalado o falte elevar permisos^).
        echo Podes probar manualmente: winget install --id Gyan.FFmpeg -e
    ) else (
        echo FFmpeg instalado correctamente ^(o winget indico que ya estaba^).
    )
)

echo.
echo  ============================================
echo    Listo.
echo    Para abrir el programa usa: INICIAR.bat
echo  ============================================
echo.
pause
