@echo off
setlocal
cd /d "%~dp0" || exit /b 1

where py.exe >nul 2>&1
if errorlevel 1 goto use_python
py -3 main.py --demo
if errorlevel 1 goto launch_failed
exit /b 0

:use_python
where python.exe >nul 2>&1
if errorlevel 1 goto missing_python
python main.py --demo
if errorlevel 1 goto launch_failed
exit /b 0

:missing_python
echo Python was not found. Install Python 3.10 or later with Tcl/Tk support.
echo See README.md.
pause
exit /b 1

:launch_failed
echo The preview could not start. See the output above and README.md.
pause
exit /b 1
