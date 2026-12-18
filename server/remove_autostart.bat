@echo off
del "%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\WiFiPrint.vbs"
taskkill /f /im pythonw.exe >nul 2>&1
echo Auto-start removed.
pause
