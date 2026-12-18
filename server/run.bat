@echo off
cd /d "%~dp0"
python -m pip install -q flask pywin32 pillow pymupdf segno pystray
netsh advfirewall firewall show rule name="WiFiPrint" >nul 2>&1
if errorlevel 1 netsh advfirewall firewall add rule name="WiFiPrint" dir=in action=allow protocol=TCP localport=8765 profile=any
python app.py --console
pause
