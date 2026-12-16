#!/usr/bin/env bash
# Домовёнок — установка на Linux/macOS
set -e
cd "$(dirname "$0")"
python3 install.py "$@"