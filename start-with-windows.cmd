@echo off
rem Double-click to make the recorder start by itself when you sign in to Windows. Double-click again to turn that off.
cd /d "%~dp0"
set "TARGET=%~dp0start-recorder.cmd"
set "LINK=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\stockLead recorder.lnk"
if exist "%LINK%" (
  del "%LINK%"
  echo Turned OFF. The recorder no longer starts by itself.
  goto end
)
powershell -NoProfile -Command "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:LINK); $s.TargetPath = $env:TARGET; $s.WindowStyle = 7; $s.Save()"
if exist "%LINK%" (echo Turned ON. The recorder starts in a minimised window the next time you sign in.) else (echo This did not work. Start the recorder with start-recorder.cmd instead.)
:end
pause
