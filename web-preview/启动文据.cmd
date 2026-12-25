@echo off
setlocal
cd /d "%~dp0"
if not defined WENJU_PYTHON_EXE if exist "%~dp0.venv\Scripts\python.exe" set "WENJU_PYTHON_EXE=%~dp0.venv\Scripts\python.exe"
if not defined WENJU_PYTHON_EXE goto missing
if not exist "%WENJU_PYTHON_EXE%" goto missing
"%WENJU_PYTHON_EXE%" -I -B -S -X utf8 "%~dp0desktop_entry.py" start
set "rc=%ERRORLEVEL%"
if /I not "%WENJU_WORKBENCH_NO_PAUSE%"=="1" if not "%rc%"=="0" pause
exit /b %rc%
:missing
echo Existing Python environment not found. No service was started or stopped. See README.md.
if /I not "%WENJU_WORKBENCH_NO_PAUSE%"=="1" pause
exit /b 2
