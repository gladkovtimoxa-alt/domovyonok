@echo off
chcp 65001 >nul
title Домовёнок — локальный агент
cd /d "%~dp0"
python agent\domovyonok.py %*