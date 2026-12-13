@echo off
setlocal
set "ICI=%~dp0"
if not exist "%ICI%.venv\Scripts\python.exe" (
  echo Installation de l environnement Python...
  python -m venv "%ICI%.venv" || exit /b 1
  "%ICI%.venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check -r "%ICI%requirements.txt" || exit /b 1
)
"%ICI%.venv\Scripts\python.exe" "%ICI%generer.py" %*
