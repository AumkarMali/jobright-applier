@echo off
cd /d "%~dp0"
echo.
echo  Building Job Applier for Windows. This takes about 5 to 10 minutes.
echo  Please leave this window open.
echo.
where py >nul 2>nul
if errorlevel 1 (
  echo  Python was not found. Install Python 3.12 from python.org, tick "Add python.exe to PATH", then run this again.
  goto fail
)
py -3.12 -m venv .venv
if errorlevel 1 goto fail
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements-build.txt
if errorlevel 1 goto fail
".venv\Scripts\python.exe" packaging\build.py
if errorlevel 1 goto fail
echo.
echo  Done. Your app is in the "release" folder.
explorer release
pause
exit /b 0
:fail
echo.
echo  Something went wrong. Copy the last few lines above and send them to me.
pause
exit /b 1
