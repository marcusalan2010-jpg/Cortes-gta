@echo off
set "GTA_STUDIO_PYTHON="
set "GTA_STUDIO_PYTHON_OPTIONS="

if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -c "import sys" >nul 2>&1
    if not errorlevel 1 (
        set "GTA_STUDIO_PYTHON=.venv\Scripts\python.exe"
        exit /b 0
    )
    echo O ambiente .venv nao funciona. Renomeie essa pasta e tente novamente.
    exit /b 1
)

py -3.12 -c "import sys; sys.exit(sys.maxsize < 2**32)" >nul 2>&1
if not errorlevel 1 (
    set "GTA_STUDIO_PYTHON=py"
    set "GTA_STUDIO_PYTHON_OPTIONS=-3.12"
    exit /b 0
)

py -3.11 -c "import sys; sys.exit(sys.maxsize < 2**32)" >nul 2>&1
if not errorlevel 1 (
    set "GTA_STUDIO_PYTHON=py"
    set "GTA_STUDIO_PYTHON_OPTIONS=-3.11"
    exit /b 0
)

python -c "import sys; sys.exit(sys.maxsize < 2**32 or sys.version_info[:2] not in [(3, 11), (3, 12)])" >nul 2>&1
if not errorlevel 1 (
    set "GTA_STUDIO_PYTHON=python"
    exit /b 0
)

echo Instale o Python 3.11 ou 3.12 de 64 bits em https://www.python.org/downloads/windows/
exit /b 1
