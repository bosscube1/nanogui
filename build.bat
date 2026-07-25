@echo off
echo Building NanoGPTWin...

REM Prefer the project's virtualenv so the build uses the pinned dependencies.
set PYI=pyinstaller
if exist "%~dp0.venv\Scripts\pyinstaller.exe" set PYI="%~dp0.venv\Scripts\pyinstaller.exe"

%PYI% --onefile --windowed --noconfirm --name NanoGPTWin --icon "assets\app.ico" --add-data "assets;assets" main.py
if errorlevel 1 ( echo Build FAILED. & pause & exit /b 1 )
echo The executable is at dist\NanoGPTWin.exe
pause
