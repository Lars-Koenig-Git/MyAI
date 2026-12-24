@echo off
setlocal
set "MYAI_PYTHON=%LOCALAPPDATA%\MyAI\venv\Scripts\python.exe"
if not exist "%MYAI_PYTHON%" set "MYAI_PYTHON=%~dp0.venv\Scripts\python.exe"
if not exist "%MYAI_PYTHON%" (
  echo Bitte zuerst setup_myai_windows.cmd starten.
  pause
  exit /b 1
)
"%MYAI_PYTHON%" -X utf8 -B "%~dp0run_myai.py" --open-browser --password-dialog --protect-new-profile %*
set "MYAI_EXIT_CODE=%ERRORLEVEL%"
if not "%MYAI_EXIT_CODE%"=="0" pause
exit /b %MYAI_EXIT_CODE%
