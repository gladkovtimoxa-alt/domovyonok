@echo off
chcp 65001 >nul
title Домовёнок — локальный агент
cd /d "%~dp0"

rem === 1. Python: если нет — ставим автоматически ===
set "PY="
where python >nul 2>&1 && set "PY=python"
if not defined PY for /d %%d in ("%LOCALAPPDATA%\Programs\Python\Python3*") do if exist "%%d\python.exe" set "PY=%%d\python.exe"
if not defined PY (
  where winget >nul 2>&1
  if not errorlevel 1 (
    echo Python не найден — ставлю автоматически (winget)...
    winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements --silent >nul 2>&1
    for /d %%d in ("%LOCALAPPDATA%\Programs\Python\Python3*") do if exist "%%d\python.exe" set "PY=%%d\python.exe"
  )
)
if not defined PY (
  echo.
  echo  [!] Python не найден и не поставился автоматически.
  echo      Сейчас откроется страница python.org — скачайте Python 3.8+,
  echo      при установке ОБЯЗАТЕЛЬНО поставьте галочку "Add Python to PATH",
  echo      затем запустите run.bat ещё раз.
  start "" https://www.python.org/downloads/
  pause
  exit /b 1
)

rem === 2. Агент: сам донастроит всё (Ollama, модель по железу, конфиг) ===
"%PY%" agent\domovyonok.py %*
echo.
pause