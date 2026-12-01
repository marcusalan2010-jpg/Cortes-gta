@echo off
setlocal EnableExtensions DisableDelayedExpansion
title GTA Cut Studio 2.0
pushd "%~dp0" || exit /b 1

call "scripts\python-windows.cmd"
if errorlevel 1 goto failed

"%GTA_STUDIO_PYTHON%" %GTA_STUDIO_PYTHON_OPTIONS% -m studio %*
if errorlevel 1 goto failed

popd
exit /b 0

:failed
echo.
echo Consulte o README.md para verificar os requisitos de instalacao.
pause
popd
exit /b 1
