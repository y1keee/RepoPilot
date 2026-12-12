@echo off
cd /d "%~dp0"
if not exist .venv (python -m venv .venv)
.venv\Scripts\python -m pip install -q customtkinter pystray pillow pyinstaller
.venv\Scripts\python repopilot.py --make-icon repopilot.ico
.venv\Scripts\pyinstaller --noconfirm --onefile --windowed --name RepoPilot --icon repopilot.ico ^
  --collect-data customtkinter --hidden-import pystray._win32 repopilot.py
echo.
echo Fertig: dist\RepoPilot.exe
