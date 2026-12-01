@echo off
setlocal EnableExtensions DisableDelayedExpansion
title GTA Cut Studio 2.0 - Legendas locais
pushd "%~dp0" || exit /b 1

echo Esta instalacao opcional baixa o transcritor e um modelo com suporte a portugues.
echo Depois do download, o GTA Cut Studio faz a transcricao sem internet.

call "scripts\python-windows.cmd"
if errorlevel 1 goto failed

if not exist ".venv\Scripts\python.exe" (
    "%GTA_STUDIO_PYTHON%" %GTA_STUDIO_PYTHON_OPTIONS% -m venv ".venv"
    if errorlevel 1 goto failed
)

".venv\Scripts\python.exe" -m pip --disable-pip-version-check install -r "scripts\requirements-legendas.txt"
if errorlevel 1 goto failed

".venv\Scripts\python.exe" "scripts\configurar_modelo.py" %*
if errorlevel 1 goto failed

echo.
echo Legendas locais instaladas. Inicie o GTA Cut Studio novamente.
pause
popd
exit /b 0

:failed
echo.
echo A instalacao das legendas nao terminou. Confira a mensagem acima.
pause
popd
exit /b 1
