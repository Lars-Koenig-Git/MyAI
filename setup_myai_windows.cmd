@echo off
setlocal
set "MYAI_ENV=%LOCALAPPDATA%\MyAI\venv"
set "MYAI_PYTHON=%MYAI_ENV%\Scripts\python.exe"
if not exist "%MYAI_PYTHON%" (
  py -3.14 -m venv "%MYAI_ENV%"
  if errorlevel 1 goto failed
)
"%MYAI_PYTHON%" -X utf8 -m pip --isolated install --disable-pip-version-check --no-cache-dir --no-compile --only-binary=:all: --require-hashes --index-url https://pypi.org/simple -r "%~dp0requirements-windows.lock" -r "%~dp0requirements-brain-db.lock"
if errorlevel 1 goto packages
"%MYAI_PYTHON%" -X utf8 -m pip --isolated check
if errorlevel 1 goto failed
"%MYAI_PYTHON%" -X utf8 -B "%~dp0tools\prepare_windows_voice.py"
if errorlevel 1 goto failed
echo MyAI ist eingerichtet. Zum Oeffnen start_myai.cmd starten.
exit /b 0

:packages
echo MyAI-Einrichtung fehlgeschlagen: Die Python-Pakete (darunter SQLCipher fuer die verschluesselte Datenbank)
echo liessen sich nicht geprueft installieren. Eine Datei passt nicht zu ihrer festgelegten Pruefsumme, oder die
echo Verbindung fehlt. Bitte die Ausgabe oben pruefen.
pause
exit /b 1

:failed
echo MyAI-Einrichtung fehlgeschlagen. Benoetigt wird Python 3.14 fuer Windows x64.
pause
exit /b 1
