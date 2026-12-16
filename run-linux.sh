#!/usr/bin/env bash
# Домовёнок — запуск агента (Linux/macOS)
cd "$(dirname "$0")"
exec python3 agent/domovyonok.py "$@"