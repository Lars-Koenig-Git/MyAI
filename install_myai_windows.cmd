@echo off
setlocal DisableDelayedExpansion
py -3.14 -X utf8 -B "%~dp0tools\install_desktop_release.py" %*
set "MYAI_EXIT_CODE=%ERRORLEVEL%"
if not "%MYAI_EXIT_CODE%"=="0" pause
exit /b %MYAI_EXIT_CODE%
