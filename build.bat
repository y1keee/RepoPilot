@echo off
cd /d "%~dp0"
if not exist .venv (python -m venv .venv)
.venv\Scripts\python -m pip install -q customtkinter pystray pillow pyinstaller
.venv\Scripts\python upkeep.py --make-icon upkeep.ico
.venv\Scripts\pyinstaller --noconfirm --onefile --windowed --name UpKeep --icon upkeep.ico ^
  --collect-data customtkinter --hidden-import pystray._win32 --add-data "assets\upkeep.png;assets" upkeep.py
echo.
echo Fertig: dist\UpKeep.exe
