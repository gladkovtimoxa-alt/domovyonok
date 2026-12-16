@echo off
chcp 65001 >nul
title Домовёнок — установка
cd /d "%~dp0"
echo.
echo  Запуск установщика Домовёнка...
echo.
python install.py %*
if errorlevel 1 (
  echo.
  echo  Ошибка установки. Код: %errorlevel%
)
echo.
pause