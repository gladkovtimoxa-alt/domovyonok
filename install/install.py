#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Домовёнок — установщик.
Сам определяет железо (ОЗУ, ЦП, GPU), выбирает оптимальную модель,
ставит Ollama (если нет), скачивает модель и проверяет работу.

Запуск:  python install.py   (или install.bat / install.sh)
"""

import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
AGENT = ROOT / "agent" / "domovyonok.py"
CONFIG = ROOT / "agent" / "config.json"

# ---------------------------------------------------------------- железо

def total_ram_gb():
    try:
        if os.name == "nt":
            import ctypes
            class MSEX(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("sllAvailExtendedVirtual", ctypes.c_ulonglong)]
            m = MSEX(); m.dwLength = ctypes.sizeof(MSEX)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
            return m.ullTotalPhys / 2**30
        mem = Path("/proc/meminfo")
        if mem.exists():
            for line in mem.read_text().splitlines():
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) / 2**20
    except Exception:
        pass
    try:
        out = subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True, timeout=10)
        if out.returncode == 0:
            return int(out.stdout.strip()) / 2**30
    except Exception:
        pass
    return 0.0


def cpu_name():
    try:
        if os.name == "nt":
            out = subprocess.run(["wmic", "cpu", "get", "name"], capture_output=True, text=True, timeout=15)
            lines = [l.strip() for l in out.stdout.splitlines() if l.strip() and "Name" not in l]
            return lines[0] if lines else platform.processor() or "неизвестен"
        if Path("/proc/cpuinfo").exists():
            for line in Path("/proc/cpuinfo").read_text(errors="replace").splitlines():
                if "model name" in line or "Model" in line:
                    return line.split(":", 1)[1].strip()
    except Exception:
        pass
    return platform.processor() or platform.machine() or "неизвестен"


def gpu_name():
    try:
        if os.name == "nt":
            out = subprocess.run(["wmic", "path", "win32_VideoController", "get", "name"],
                                 capture_output=True, text=True, timeout=15)
            lines = [l.strip() for l in out.stdout.splitlines() if l.strip() and "Name" not in l]
            return "; ".join(dict.fromkeys(lines)) if lines else "нет/не определена"
        for cmd in (["lspci"],):
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
            gpus = [l for l in out.stdout.splitlines() if "VGA" in l or "3D" in l]
            if gpus:
                return "; ".join(g.split(":", 2)[-1].strip() for g in gpus)
    except Exception:
        pass
    return "нет/не определена"


def pick_model(ram_gb, gpu):
    """Таблица оптимального выбора модели по объёму ОЗУ и наличию GPU."""
    has_gpu = gpu and "не определена" not in gpu and gpu.lower() != "нет/не определена"
    if ram_gb < 4:
        tier, why = "qwen2.5:0.5b", "ОЗУ < 4 ГБ — совсем старое железо, микро-модель"
    elif ram_gb < 8:
        tier, why = "qwen2.5:1.5b", "ОЗУ 4–8 ГБ — лёгкая модель, быстро на CPU"
    elif ram_gb < 16:
        tier = "qwen2.5:3b" if not has_gpu else "qwen2.5:7b"
        why = "ОЗУ 8–16 ГБ" + (" + GPU → можно 7B" if has_gpu else " — модель 3B")
    elif ram_gb < 32:
        tier, why = ("qwen2.5:7b" if not has_gpu else "qwen2.5:14b"), "ОЗУ 16–32 ГБ" + (" + GPU → 14B" if has_gpu else " — модель 7B")
    else:
        tier, why = "qwen2.5:14b", "ОЗУ ≥ 32 ГБ — комфортная зона, 14B"
    return tier, why, has_gpu


# ---------------------------------------------------------------- действия

def run(cmd, **kw):
    print("  $ " + (cmd if isinstance(cmd, str) else " ".join(cmd)), flush=True)
    return subprocess.run(cmd, shell=isinstance(cmd, str), **kw)


def have(cmd):
    return shutil.which(cmd) is not None


def main():
    print("=" * 62)
    print("  ДОМОВЁНОК — установка локального агента на ваше железо")
    print("=" * 62)

    ram = total_ram_gb()
    cpu = cpu_name()
    gpu = gpu_name()
    model, why, has_gpu = pick_model(ram, gpu)

    print("\n[1/5] Обнаружено железо:")
    print("  ОЗУ:      %.1f ГБ" % ram)
    print("  ЦП:       %s" % cpu)
    print("  GPU:      %s" % gpu)
    print("  Ядро:     Python %s" % platform.python_version())
    print("\n[2/5] Выбрана модель: %s" % model)
    print("  Причина: %s" % why)

    # Ollama
    print("\n[3/5] Ollama:")
    if have("ollama"):
        print("  уже установлена: %s" % shutil.which("ollama"))
    else:
        print("  не найдена. Варианты установки:")
        if os.name == "nt":
            print("    winget install --id Ollama.Ollama")
            print("    или скачайте OllamaSetup.exe с https://ollama.com/download")
        else:
            print("    curl -fsSL https://ollama.com/install.sh | sh")
        ans = input("  Попробовать установить автоматически? [y/N] ").strip().lower()
        if ans in ("y", "y", "д", "да"):
            try:
                if os.name == "nt":
                    run("winget install --id Ollama.Ollama --accept-source-agreements --accept-package-agreements")
                else:
                    run("curl -fsSL https://ollama.com/install.sh | sh")
            except Exception as e:
                print("  Не удалось: %s. Установите Ollama вручную и запустите установку снова." % e)
        if not have("ollama"):
            print("  [!] Ollama недоступна — установите её и повторите запуск install.")
            sys.exit(1)

    # Сервер
    print("\n[4/5] Сервер Ollama и модель %s:" % model)
    try:
        import urllib.request
        urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=3)
        print("  сервер уже работает (127.0.0.1:11434)")
    except Exception:
        print("  запускаю `ollama serve` в фоне...")
        try:
            if os.name == "nt":
                subprocess.Popen("ollama serve", shell=True,
                                 creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0)
            else:
                subprocess.Popen(["ollama", "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 start_new_session=True)
            import time
            for _ in range(15):
                time.sleep(1)
                try:
                    import urllib.request
                    urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=2)
                    print("  сервер запущен")
                    break
                except Exception:
                    continue
        except Exception as e:
            print("  [!] Не удалось запустить сервер: %s" % e)

    # Скачивание модели
    listed = subprocess.run(["ollama", "list"], capture_output=True, text=True).stdout.lower()
    base_tag = model.split(":")[0]
    if base_tag not in listed:
        print("  скачиваю модель (первый раз может занять время)...")
        rc = run(["ollama", "pull", model]).returncode
        if rc != 0:
            print("  [!] Не скачалось. Проверьте интернет и запустите: ollama pull %s" % model)
            sys.exit(1)
    else:
        print("  модель уже на диске")

    # Конфиг агента
    cfg = {
        "base_url": "http://127.0.0.1:11434/v1",
        "model": model,
        "num_ctx": 8192 if ram >= 16 else 4096,
        "temperature": 0.3,
        "workspace": "~/Domovyonok-workspace",
        "tools_enabled": True,
        "max_tool_rounds": 8,
        "timeout": 180,
    }
    CONFIG.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n[5/5] Настройки записаны: %s" % CONFIG)

    # Самопроверка
    print("\nПроверка: запрашиваю модель...")
    rc = subprocess.run([sys.executable, str(AGENT), "--selftest"]).returncode

    print("\n" + "=" * 62)
    if rc == 0:
        print("  ГОТОВО! Агент установлен и работает.")
        print("  Запуск:  run.bat (Windows) или ./run.sh (Linux/macOS)")
        print("  Либо вручную:  python agent\\domovyonok.py")
    else:
        print("  Установка завершена, но самопроверка выявила проблемы — смотрите вывод выше.")
    print("=" * 62)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nУстановка прервана.")
        sys.exit(1)