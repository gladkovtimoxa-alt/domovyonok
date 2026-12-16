#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Домовёнок — установщик. ПОЛНОСТЬЮ АВТОМАТИЧЕСКИЙ, без вопросов.

Делает всё сам:
  1. определяет железо (ОЗУ, ЦП, GPU);
  2. выбирает оптимальную модель по таблице (с цепочкой фолбэков);
  3. ставит Ollama, если её нет (winget → прямая загрузка, тихо);
  4. поднимает сервер и скачивает модель;
  5. пишет config.json и гоняет самопроверку.

Запуск:  python install.py  (или install.bat / install.sh)
Ключ:   --model ИМЯ — принудительно задать модель (по умолчанию — авто).
"""

import argparse
import json
import os
import platform
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
AGENT = ROOT / "agent" / "domovyonok.py"
CONFIG = ROOT / "agent" / "config.json"

sys.path.insert(0, str(ROOT / "agent"))
import domovyonok as dom  # единый источник правды: детекция железа, pick_model, MODEL_POOL

OLLAMA_WIN_URL = "https://ollama.com/download/OllamaSetup.exe"  # резерв; основное — dom.install_ollama_auto()
OLLAMA_LINUX_URL = "https://ollama.com/install.sh"


def say(msg=""):
    print(msg, flush=True)


def have(cmd):
    from shutil import which
    return which(cmd)


def ollama_installed():
    return dom.find_ollama()


def install_ollama_auto():
    """Полностью автоматическая установка Ollama, без вопросов:
    winget → прямая загрузка OllamaSetup.exe (тихо) → curl-скрипт (Linux)."""
    say("  Ollama не найдена — ставлю автоматически...")
    # 1) winget (Windows 10/11)
    try:
        if have("winget"):
            rc = subprocess.run(["winget", "install", "-e", "--id", "Ollama.Ollama",
                                 "--accept-source-agreements", "--accept-package-agreements",
                                 "--silent"]).returncode
            if rc == 0:
                p = ollama_installed()
                if p:
                    say("  Ollama установлена (winget): %s" % p)
                    return p
    except Exception:
        pass
    # 2) прямая загрузка установщика Windows (тихий режим Inno Setup)
    if os.name == "nt":
        try:
            import tempfile
            dest = Path(tempfile.gettempdir()) / "OllamaSetup.exe"
            say("  Скачиваю %s ..." % OLLAMA_WIN_URL)
            urllib.request.urlretrieve(OLLAMA_WIN_URL, str(dest))
            say("  Тихая установка...")
            subprocess.run([str(dest), "/VERYSILENT", "/NORESTART"], timeout=1800)
            for _ in range(15):
                p = ollama_installed()
                if p:
                    say("  Ollama установлена: %s" % p)
                    return p
                time.sleep(2)
        except Exception as e:
            say("  [!] Прямая установка не удалась: %s" % e)
    # 3) Linux/macOS
    else:
        try:
            rc = subprocess.run("curl -fsSL %s | sh" % OLLAMA_LINUX_URL,
                                shell=True, timeout=1800).returncode
            if rc == 0:
                p = ollama_installed()
                if p:
                    say("  Ollama установлена: %s" % p)
                    return p
        except Exception:
            pass
    return ""


def ensure_server(ollama_path):
    url = "http://127.0.0.1:11434/api/tags"
    try:
        urllib.request.urlopen(url, timeout=3).read(64)
        say("  Сервер уже работает (127.0.0.1:11434)")
        return True
    except Exception:
        pass
    say("  Запускаю сервер (ollama serve)...")
    try:
        if os.name == "nt":
            subprocess.Popen([ollama_path, "serve"], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            subprocess.Popen([ollama_path, "serve"], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
    except Exception as e:
        say("  [!] Не удалось запустить сервер: %s" % e)
        return False
    for _ in range(20):
        time.sleep(1)
        try:
            urllib.request.urlopen(url, timeout=2).read(64)
            say("  Сервер запущен")
            return True
        except Exception:
            continue
    say("  [!] Сервер не ответил за 20 секунд")
    return False


def _listed(ollama_path):
    """Полные имена моделей на сервере (в нижнем регистре).
    Сравнивать нужно ПОЛНОЕ имя с тегом, а не баз — иначе qwen2.5:1.5b
    ложно считается 'already on disk' для qwen2.5:14b."""
    out = subprocess.run([ollama_path, "list"], capture_output=True, text=True).stdout.lower()
    names = set()
    for line in out.splitlines()[1:]:
        name = line.strip().split()[0] if line.strip() else ""
        if name:
            names.add(name)
    return names


def pull_with_fallback(ollama_path, preferred):
    """Скачивает модель согласно железу; при неудаче перебирает ближайшие
    из пула — установка не привязана к одной модели."""
    ti = dom._pool_index(preferred)
    candidates = [preferred]
    candidates.extend(sorted([m for m in dom.MODEL_POOL if m != preferred],
                             key=lambda m: abs(dom._pool_index(m) - ti)))
    for cand in candidates:
        if cand.lower() in _listed(ollama_path):
            say("  Модель %s уже на диске" % cand)
            return cand
        say("  Скачиваю %s (первый раз может занять время)..." % cand)
        try:
            rc = subprocess.run([ollama_path, "pull", cand]).returncode
        except Exception:
            rc = 1
        if rc == 0 and cand.lower() in _listed(ollama_path):
            say("  Модель %s готова" % cand)
            return cand
        say("  [!] %s не скачалась — пробую следующую по железу" % cand)
    return ""


def main():
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument("--model", help="принудительно задать модель")
    args, _ = ap.parse_known_args()

    say("=" * 62)
    say("  ДОМОВЁНОК — установка (полностью автоматически)")
    say("=" * 62)

    ram = dom.hw_ram_gb()
    cpu = dom.hw_cpu_name()
    gpu = dom.hw_gpu_name()
    model, why = dom.pick_model(ram, bool(gpu))
    if args.model:
        model, why = args.model, "задана вручную (--model)"

    say("\n[1/5] Обнаружено железо:")
    say("  ОЗУ:  %.1f ГБ" % ram)
    say("  ЦП:       %s" % cpu)
    say("  GPU:  %s" % (gpu or "нет"))
    say("  Ядро:    Python %s" % platform.python_version())
    say("\n[2/5] Модель выбрана по железу: %s" % model)
    say("  Причина: %s" % why)

    say("\n[3/5] Ollama:")
    ollama = ollama_installed()
    if ollama:
        say("  уже установлена: %s" % ollama)
    else:
        ollama = install_ollama_auto()
    if not ollama:
        say("  [!] Не удалось установить Ollama автоматически.")
        say("      Поставьте вручную: https://ollama.com/download и повторите запуск.")
        sys.exit(1)

    say("\n[4/5] Сервер и модель:")
    ensure_server(ollama)
    final_model = pull_with_fallback(ollama, model)
    if not final_model:
        say("  [!] Не удалось скачать ни одну модель. Проверьте интернет и повторите.")
        sys.exit(1)

    cfg = dict(dom.DEFAULT_CONFIG)
    cfg["model"] = final_model
    cfg["num_ctx"] = 8192 if ram >= 16 else 4096
    CONFIG.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    say("\n[5/5] Настройки записаны: %s" % CONFIG)

    say("\nСамопроверка...")
    rc = subprocess.run([sys.executable, str(AGENT), "--selftest"]).returncode

    say("\n" + "=" * 62)
    if rc == 0:
        say("  ГОТОВО! Домовёнок установлен и работает.")
        say("  Запуск: run.bat (Windows) или ./run.sh (Linux/macOS)")
    else:
        say("  Установка завершена, но самопроверка нашла проблемы — смотрите выше.")
    say("=" * 62)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        say("\nУстановка прервана.")
        sys.exit(1)