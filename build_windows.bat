@echo off
REM ---------------------------------------------------------------
REM Build DhanBreakoutTerminal.exe locally on Windows.
REM Requires: Python 3.10+ from python.org (includes tkinter) and pip.
REM
REM Note: some antivirus products flag unsigned PyInstaller onefile
REM binaries. If Windows Defender complains, add an exclusion or
REM build with --onedir instead of --onefile.
REM ---------------------------------------------------------------
cd /d "%~dp0"

where python >nul 2>nul || (echo Python not found on PATH. Install Python 3.10+ from python.org and re-run. & exit /b 1)

echo Installing dependencies...
python -m pip install --upgrade pip >nul
python -m pip install -r requirements.txt pyinstaller || exit /b 1

echo Running regression tests...
python tests\test_engine.py || exit /b 1

echo Building executable...
python -m PyInstaller --clean --noconfirm --onefile --windowed ^
    --name DhanBreakoutTerminal ^
    dhan_breakout_terminal.py || exit /b 1

echo.
echo Done. Executable: dist\DhanBreakoutTerminal.exe
pause
