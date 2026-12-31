@echo off
rem Build V2RayRouter.exe (Windows, one file, no console).
rem Requires: uv (https://docs.astral.sh/uv/) or ready .build-venv.
setlocal
cd /d "%~dp0"

if not exist ".build-venv\Scripts\python.exe" (
    uv venv .build-venv --python 3.13 || exit /b 1
)
".build-venv\Scripts\python.exe" -m PyInstaller --version >nul 2>&1
if errorlevel 1 (
    uv pip install --python ".build-venv\Scripts\python.exe" pyinstaller || exit /b 1
)

".build-venv\Scripts\python.exe" -m PyInstaller ^
    --noconfirm --clean --onefile --windowed ^
    --name V2RayRouter ^
    --distpath dist --workpath build --specpath build ^
    vpntool_gui.py || exit /b 1

echo Done: %~dp0dist\V2RayRouter.exe
endlocal
