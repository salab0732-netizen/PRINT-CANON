@echo off
cd /d "%~dp0"
set "VBS=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\WiFiPrint.vbs"
> "%VBS%" echo Set sh = CreateObject("WScript.Shell")
>> "%VBS%" echo sh.CurrentDirectory = "%~dp0"
>> "%VBS%" echo sh.Run "pythonw app.py", 0, False
netsh advfirewall firewall show rule name="WiFiPrint" >nul 2>&1
if errorlevel 1 netsh advfirewall firewall add rule name="WiFiPrint" dir=in action=allow protocol=TCP localport=8765 profile=any
echo Done. WiFi Print will start automatically with Windows.
echo To start it now: double-click "%VBS%"
pause
