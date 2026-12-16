#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Домовёнок v1.0 — локальный агент для старого железа.

Работает полностью на компьютере пользователя: Ollama, LM Studio или
llama.cpp (любой OpenAI-совместимый API). Облако не используется.
Только стандартная библиотека Python 3.8+ — ничего ставить через pip не нужно.

Возможности:
  - чат с локальной моделью (потоковый вывод);
  - инструменты: калькулятор, файлы (песочница), системные команды
    (с подтверждением), поиск в сети (DuckDuckGo), Википедия,
    сведения о системе, заметки (память);
  - режимы: чат, разовый вопрос (--ask), самопроверка (--selftest).

Запуск:
  python domovyonok.py                    # чат
  python domovovok.py --ask "вопрос"      # разовый вопрос
  python domovyonok.py --selftest          # проверка связности
  python domovyonok.py --model qwen2.5:3b # выбрать модель
"""

import argparse
import ast
import ctypes
import json
import math
import operator
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

VERSION = "1.1.0"
APP_NAME = "Домовёнок"
APP_DIR = Path(__file__).resolve().parent
SKILLS_DIR = APP_DIR.parent / "skills"
CONFIG_PATH = APP_DIR / "config.json"

DEFAULT_CONFIG = {
    "base_url": "http://127.0.0.1:11434/v1",
    "model": "qwen2.5:7b",
    "num_ctx": 4096,
    "temperature": 0.3,
    "workspace": "~/Domovyonok-workspace",
    "tools_enabled": True,
    "max_tool_rounds": 8,
    "timeout": 180,
}

# ---------------------------------------------------------------- авто-настройка по железу

MODEL_POOL = ["qwen2.5:0.5b", "qwen2.5:1.5b", "qwen2.5:3b",
              "qwen2.5:7b", "qwen2.5:14b", "qwen2.5:32b"]


def hw_ram_gb():
    total, _used = _ram_info()
    return total or 0.0


def hw_cpu_name():
    try:
        if os.name == "nt":
            out = subprocess.run(["wmic", "cpu", "get", "name"], capture_output=True, text=True, timeout=15)
            lines = [l.strip() for l in out.stdout.splitlines() if l.strip() and "Name" not in l]
            if lines:
                return lines[0]
        if Path("/proc/cpuinfo").exists():
            for line in Path("/proc/cpuinfo").read_text(errors="replace").splitlines():
                if "model name" in line.lower():
                    return line.split(":", 1)[1].strip()
    except Exception:
        pass
    return platform.processor() or platform.machine() or "неизвестен"


def hw_gpu_name():
    try:
        if os.name == "nt":
            out = subprocess.run(["wmic", "path", "win32_VideoController", "get", "name"],
                                 capture_output=True, text=True, timeout=15)
            lines = [l.strip() for l in out.stdout.splitlines() if l.strip() and "Name" not in l]
            if lines:
                return "; ".join(dict.fromkeys(lines))
        else:
            out = subprocess.run(["lspci"], capture_output=True, text=True, timeout=15)
            gpus = [l for l in out.stdout.splitlines() if "VGA" in l or "3D" in l]
            if gpus:
                return "; ".join(g.split(":", 2)[-1].strip() for g in gpus)
    except Exception:
        pass
    return ""


def pick_model(ram_gb, has_gpu):
    """Оптимальная модель под железо. Не привязана к одному варианту:
    при недоступности агент переберёт MODEL_POOL и выберет ближайшую."""
    if ram_gb < 4:
        return "qwen2.5:0.5b", "ОЗУ < 4 ГБ — микро-модель"
    if ram_gb < 8:
        return "qwen2.5:1.5b", "ОЗУ 4–8 ГБ — лёгкая модель, быстро на CPU"
    if ram_gb < 16:
        return ("qwen2.5:7b" if has_gpu else "qwen2.5:3b"), \
            "ОЗУ 8–16 ГБ" + (" + GPU → 7B" if has_gpu else " — 3B")
    if ram_gb < 32:
        return ("qwen2.5:14b" if has_gpu else "qwen2.5:7b"), \
            "ОЗУ 16–32 ГБ" + (" + GPU → 14B" if has_gpu else " — 7B")
    return "qwen2.5:14b", "ОЗУ ≥ 32 ГБ — комфортная зона"


def find_ollama():
    p = shutil.which("ollama")
    if p:
        return p
    la = os.environ.get("LOCALAPPDATA", "")
    candidates = [
        Path(la) / "Programs" / "Ollama" / "ollama.exe",
        Path(la) / "Ollama" / "ollama.exe",
        Path("/usr/local/bin/ollama"),
        Path.home() / ".ollama" / "bin" / "ollama",
    ]
    for c in candidates:
        try:
            if str(c) and c.exists():
                return str(c)
        except OSError:
            continue
    return ""


OLLAMA_SETUP_URL = "https://ollama.com/download/OllamaSetup.exe"
OLLAMA_LINUX_INSTALL = "https://ollama.com/install.sh"


def _download_with_progress(url, dest, label="скачивание"):
    seen = {"pct": -1}

    def hook(blocks, block_size, total_size):
        done = blocks * block_size
        if total_size > 0:
            pct = min(100, done * 100 // total_size)
            if pct != seen["pct"]:
                seen["pct"] = pct
                sys.stdout.write("\r  %s: %d%% (%.1f МБ)" % (label, pct, done / 2**20))
                sys.stdout.flush()

    urllib.request.urlretrieve(url, str(dest), reporthook=hook)
    sys.stdout.write("\n")


def install_ollama_auto():
    """Полностью автоматическая установка Ollama, без вопросов:
    winget → тихая загрузка OllamaSetup.exe → curl-скрипт (Linux/macOS)."""
    log("  Ollama не найдена — устанавливаю автоматически (один раз, ~сотни МБ)...")
    # 1) winget (Windows 10/11)
    try:
        if shutil.which("winget"):
            rc = subprocess.run(["winget", "install", "-e", "--id", "Ollama.Ollama",
                                 "--accept-source-agreements", "--accept-package-agreements",
                                 "--silent"]).returncode
            if rc == 0:
                p = find_ollama()
                if p:
                    log("  Ollama установлена (winget): %s" % p)
                    return p
    except Exception:
        pass
    # 2) прямая загрузка установщика Windows (тихий режим Inno Setup)
    if os.name == "nt":
        try:
            import tempfile
            dest = Path(tempfile.gettempdir()) / "OllamaSetup.exe"
            log("  Скачиваю OllamaSetup.exe...")
            _download_with_progress(OLLAMA_SETUP_URL, dest, "Ollama")
            log("  Тихая установка Ollama (может занять несколько минут)...")
            subprocess.run([str(dest), "/VERYSILENT", "/NORESTART", "/SUPPRESSMSGBOXES"], timeout=1800)
            for _ in range(15):
                p = find_ollama()
                if p:
                    log("  Ollama установлена: %s" % p)
                    return p
                time.sleep(2)
        except Exception as e:
            log("  [!] Прямая установка не удалась: %s" % e)
    # 3) Linux/macOS
    else:
        try:
            rc = subprocess.run("curl -fsSL %s | sh" % OLLAMA_LINUX_INSTALL,
                                shell=True, timeout=1800).returncode
            if rc == 0:
                p = find_ollama()
                if p:
                    log("  Ollama установлена: %s" % p)
                    return p
        except Exception:
            pass
    return ""


def _server_up(cfg):
    try:
        with _request(cfg["base_url"].rstrip("/") + "/models", timeout=3) as r:
            r.read(64)
        return True
    except Exception:
        return False


def ensure_backend(cfg, wait=30):
    """Поднимает `ollama serve`, если сервер недоступен; если Ollama вообще
    нет — ставит её автоматически. Полностью автоматом, без вопросов."""
    if _server_up(cfg):
        return True
    ollama = find_ollama()
    if not ollama:
        ollama = install_ollama_auto()
    if not ollama:
        log("[!] Не удалось установить Ollama автоматически.")
        log("    Поставьте вручную: https://ollama.com/download и повторите.")
        return False
    try:
        if os.name == "nt":
            subprocess.Popen([ollama, "serve"], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            subprocess.Popen([ollama, "serve"], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
    except Exception:
        return False
    for _ in range(wait):
        time.sleep(1)
        if _server_up(cfg):
            log("[i] Сервер Ollama запущен автоматически (%s)" % cfg["base_url"])
            return True
    return False


def _pool_index(model):
    """Индекс модели в MODEL_POOL по ПОЛНОМУ имени (баз+тег).
    Сравнение только по баз ('qwen2.5') неверно: у всего семейства один баз."""
    try:
        return MODEL_POOL.index(model)
    except ValueError:
        pass
    try:
        base, tag = model.split(":", 1)
        for i, m in enumerate(MODEL_POOL):
            mb, mt = m.split(":", 1)
            if mb == base and tag.startswith(mt):
                return i
    except Exception:
        pass
    return -1


def ensure_model(cfg, auto_pull=True):
    """Гарантирует, что рабочая модель есть на сервере: иначе скачивает
    согласно железу, а при неудаче переключается на ближайшую доступную."""
    models = list_models(cfg)
    if not models:
        return  # сервер недоступен — не мешаем, ошибки появятся при обращении
    target = cfg.get("model")
    if target in models:
        return
    ollama = find_ollama()
    if auto_pull and ollama:
        log("")
        log("⬇️  Модели %s нет на сервере — скачиваю автоматически (первый раз может занять время)..." % target)
        try:
            rc = subprocess.run([ollama, "pull", target]).returncode
        except Exception:
            rc = 1
        models = list_models(cfg)
        if rc == 0 and target in models:
            log("✅ Модель %s готова — всё работает" % target)
            return
    # фолбэк: ближайшая доступная модель из пула
    pool_avail = [m for m in models if _pool_index(m) >= 0]
    if pool_avail:
        ti = _pool_index(target)
        best = min(pool_avail, key=lambda m: abs(_pool_index(m) - ti))
        log("[!] Модель %s недоступна — переключился на %s (сменить: /model имя)" % (target, best))
        cfg["model"] = best
    else:
        log("[!] Рабочей модели нет. Доступно на сервере: %s. Смените: /model имя"
            % ", ".join(models[:6]))


def ensure_config():
    """Первый запуск без config.json: создать его по железу.
    Если в существующем конфиге модель тяжелее, чем нужно этому ПК —
    заменить на подходящую (лечит само себя, даже на 8 ГБ ОЗУ)."""
    if CONFIG_PATH.exists():
        try:
            cur = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            m = cur.get("model", "")
            if m and _pool_index(m) >= 0:
                ideal, _why = pick_model(hw_ram_gb(), bool(hw_gpu_name()))
                if _pool_index(m) - _pool_index(ideal) > 1:
                    cur["model"] = ideal
                    CONFIG_PATH.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
                    log("[i] Модель %s тяжеловата для этого ПК — переключено на %s" % (m, ideal))
        except Exception:
            pass
        return False
    ram = hw_ram_gb()
    gpu = hw_gpu_name()
    model, why = pick_model(ram, bool(gpu))
    cfg = dict(DEFAULT_CONFIG)
    cfg["model"] = model
    cfg["num_ctx"] = 8192 if ram >= 16 else 4096
    CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    log("[i] Первый запуск: config.json создан. Модель %s выбрана по железу "
        "(ОЗУ %.1f ГБ, GPU: %s) — %s" % (model, ram, gpu or "нет", why))
    return True


# ---------------------------------------------------------------- HTTP

def log(msg):
    print(msg, flush=True)


def human_size(n):
    for unit in ("Б", "КБ", "МБ", "ГБ", "ТБ"):
        if n < 1024:
            return "%.1f %s" % (n, unit)
        n /= 1024.0
    return "%.1f ПБ" % n


def load_config(overrides=None):
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        try:
            cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
        except Exception as e:
            log("[!] Не удалось прочитать config.json (%s), использую значения по умолчанию" % e)
    if overrides:
        cfg.update({k: v for k, v in overrides.items() if v is not None})
    return cfg


def save_config(cfg):
    CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def workspace_dir(cfg):
    p = Path(os.path.expanduser(cfg.get("workspace", "~/Domovyonok-workspace")))
    p.mkdir(parents=True, exist_ok=True)
    return p


# ---------------------------------------------------------------- HTTP

class AgentError(Exception):
    pass


def _request(url, payload=None, timeout=60):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url, data=data,
        headers={"Content-Type": "application/json", "User-Agent": "Domovyonok/%s" % VERSION},
    )
    return urllib.request.urlopen(req, timeout=timeout)


def list_models(cfg):
    url = cfg["base_url"].rstrip("/") + "/models"
    try:
        with _request(url, timeout=10) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
        models = data.get("data") or data.get("models") or []
        names = []
        for m in models:
            if isinstance(m, dict):
                names.append(m.get("name") or m.get("id") or "?")
            else:
                names.append(str(m))
        return names
    except Exception:
        return []


def _friendly_conn_error(e, cfg):
    return ("Не могу соединиться с моделью по адресу %s.\n"
            "  Проверьте: (1) сервер запущен (для Ollama: команда `ollama serve`);\n"
            "  (2) адрес и порт в config.json; (3) брандмауэр не блокирует порт.\n"
            "  ошибка исходного соединения: %s" % (cfg["base_url"], e))


def chat_completion(cfg, messages, tools=None, stream=True):
    """Возвращает {"content": str, "tool_calls": [...], "finish": str|None}."""
    url = cfg["base_url"].rstrip("/") + "/chat/completions"
    payload = {
        "model": cfg["model"],
        "messages": messages,
        "stream": stream,
        "temperature": cfg.get("temperature", 0.3),
        "options": {"num_ctx": int(cfg.get("num_ctx", 4096))},
    }
    use_tools = tools if (tools and cfg.get("tools_enabled", True)) else None
    if use_tools:
        payload["tools"] = use_tools

    timeout = cfg.get("timeout", 180)
    try:
        resp = _request(url, payload, timeout=timeout)
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", "replace")[:300]
        except Exception:
            pass
        if use_tools and e.code in (400, 404, 422, 500, 501):
            # Модель/сервер не понял tools — падаем в режим обычного чата.
            cfg["_tools_degraded"] = True
            log("[!] Сервер не поддерживает tools (%s). Продолжаю без инструментов." % e.code)
            payload.pop("tools", None)
            try:
                resp = _request(url, payload, timeout=timeout)
            except urllib.error.HTTPError as e2:
                raise AgentError("Ошибка API %s: %s" % (e2.code, e2.read().decode('utf-8', 'replace')[:300]))
            except urllib.error.URLError as e2:
                raise AgentError(_friendly_conn_error(e2, cfg))
        else:
            raise AgentError("Ошибка API %s: %s" % (e.code, body or str(e)))
    except urllib.error.URLError as e:
        raise AgentError(_friendly_conn_error(e, cfg))

    if not stream:
        with resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        tcs = []
        for i, tc in enumerate(msg.get("tool_calls") or []):
            fn = tc.get("function") or {}
            tcs.append({"id": tc.get("id") or "call_%d" % i,
                        "name": fn.get("name") or "",
                        "args": fn.get("arguments") or "{}"})
        return {"content": msg.get("content") or "", "tool_calls": tcs,
                "finish": choice.get("finish_reason")}

    content_parts = []
    tc_map = {}
    finish = None
    with resp:
        for raw in resp:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            data_str = line[len("data:"):].strip()
            if data_str == "[DONE]":
                break
            try:
                chunk = json.loads(data_str)
            except ValueError:
                continue
            choices = chunk.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta") or {}
            piece = delta.get("content")
            if piece:
                content_parts.append(piece)
                sys.stdout.write(piece)
                sys.stdout.flush()
            for tc in delta.get("tool_calls") or []:
                idx = tc.get("index", 0)
                slot = tc_map.setdefault(idx, {"id": "", "name": "", "args": ""})
                if tc.get("id") and not slot["id"]:
                    slot["id"] = tc["id"]
                fn = tc.get("function") or {}
                if fn.get("name") and not slot["name"]:
                    slot["name"] = fn["name"]
                if fn.get("arguments"):
                    slot["args"] += fn["arguments"]
            fr = choices[0].get("finish_reason")
            if fr:
                finish = fr
    tool_calls = [dict(v, id=v["id"] or "call_%d" % i) for i, (_, v) in enumerate(sorted(tc_map.items()))]
    return {"content": "".join(content_parts), "tool_calls": tool_calls, "finish": finish}


# ---------------------------------------------------------------- инструменты

SAFE_FUNCS = {
    "sqrt": math.sqrt, "sin": math.sin, "cos": math.cos, "tan": math.tan,
    "log": math.log, "log10": math.log10, "exp": math.exp, "abs": abs,
    "min": min, "max": max, "round": round, "pow": pow,
    "floor": math.floor, "ceil": math.ceil, "factorial": math.factorial,
    "pi": math.pi, "e": math.e, "tau": math.tau,
}
_BINOPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
           ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv,
           ast.Mod: operator.mod, ast.Pow: operator.pow}
_UNOPS = {ast.USub: operator.neg, ast.UAdd: operator.pos}


def _calc_node(n):
    if isinstance(n, ast.Expression):
        return _calc_node(n.body)
    if isinstance(n, ast.Constant):
        if isinstance(n.value, (int, float)):
            return n.value
        raise ValueError("только числа")
    if isinstance(n, ast.BinOp) and type(n.op) in _BINOPS:
        if isinstance(n.op, ast.Pow):
            r = _calc_node(n.right)
            if isinstance(r, (int, float)) and abs(r) > 1024:
                raise ValueError("слишком большая степень (максимум 1024)")
        return _BINOPS[type(n.op)](_calc_node(n.left), _calc_node(n.right))
    if isinstance(n, ast.UnaryOp) and type(n.op) in _UNOPS:
        return _UNOPS[type(n.op)](_calc_node(n.operand))
    if isinstance(n, ast.Call) and isinstance(n.func, ast.Name):
        fname = n.func.id
        if fname in SAFE_FUNCS and callable(SAFE_FUNCS[fname]):
            args = [_calc_node(a) for a in n.args]
            return SAFE_FUNCS[fname](*args)
        raise ValueError("функция не разрешена: %s" % fname)
    if isinstance(n, ast.Name) and n.id in SAFE_FUNCS:
        v = SAFE_FUNCS[n.id]
        if callable(v):
            raise ValueError("функция требует скобки: %s()" % n.id)
        return v
    raise ValueError("выражение не поддерживается")


def tool_calculator(expression):
    if len(str(expression)) > 500:
        raise ValueError("выражение слишком длинное")
    try:
        node = ast.parse(str(expression), mode="eval")
    except SyntaxError:
        raise ValueError("не удалось разобрать выражение")
    result = _calc_node(node)
    if isinstance(result, float) and result.is_integer():
        result = int(result)
    return str(result)


def _safe_path(cfg, rel):
    base = workspace_dir(cfg).resolve()
    target = (base / str(rel or "")).resolve()
    if os.path.commonpath([str(base), str(target)]) != str(base):
        raise ValueError("путь вне рабочей папки: %s" % rel)
    return target


def tool_list_files(cfg, path="."):
    target = _safe_path(cfg, path)
    if not target.exists():
        return "папка не существует: %s" % path
    if target.is_file():
        st = target.stat()
        return "%s (файл, %s, изменён %s)" % (target.name, human_size(st.st_size),
                                              datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"))
    lines = []
    for entry in sorted(target.iterdir(), key=lambda p: (p.is_file(), p.name.lower()))[:200]:
        try:
            st = entry.stat()
            kind = "файл" if entry.is_file() else "папка"
            size = human_size(st.st_size) if entry.is_file() else ""
            lines.append("%s%s %s" % (entry.name + "/" if entry.is_dir() else "", kind, size))
        except OSError:
            lines.append(entry.name)
    return "Содержимое %s:\n" % target + "\n".join(lines) if lines else "Папка пуста."


def tool_read_file(cfg, path, max_chars=8000):
    target = _safe_path(cfg, path)
    if not target.exists() or not target.is_file():
        return "файл не найден: %s" % path
    text = target.read_text(encoding="utf-8", errors="replace")
    if len(text) > max_chars:
        text = text[:max_chars] + "\n... [обрезано]"
    return text


def tool_write_file(cfg, path, content):
    target = _safe_path(cfg, path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(str(content), encoding="utf-8")
    return "Записано: %s (%s)" % (target, human_size(target.stat().st_size))


def confirm(question, auto_yes=False):
    if auto_yes:
        return True
    try:
        ans = input("\n[?] %s [y/N] " % question).strip().lower()
    except (EOFError, KeyboardInterrupt):
        return False
    return ans in ("y", "yes", "д", "да", "ё", "е")


def tool_run_command(cfg, command, auto_yes=False):
    command = str(command).strip()
    if not command:
        return "пустая команда"
    if not confirm("Выполнить команду: %s" % command, auto_yes):
        return "Пользователь отклонил выполнение команды."
    timeout = 90
    try:
        if os.name == "nt":
            proc = subprocess.run(["cmd", "/c", command], capture_output=True, timeout=timeout)
        else:
            proc = subprocess.run(["/bin/sh", "-c", command], capture_output=True, timeout=timeout)
        out = (proc.stdout or b"").decode("utf-8", "replace")
        err = (proc.stderr or b"").decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        return "Команда превысила тайм-аут %d с и была остановлена." % timeout
    except OSError as e:
        return "Ошибка запуска: %s" % e
    result = "Код возврата: %d\n" % proc.returncode
    if out.strip():
        result += "Вывод:\n" + out[-4000:]
    if err.strip():
        result += "Ошибки:\n" + err[-2000:]
    if not out.strip() and not err.strip():
        result += "(без вывода)"
    return result


def tool_web_search(query):
    query = str(query).strip()
    if not query:
        return "пустой запрос"
    url = "https://html.duckduckgo.com/html/?q=" + urllib.parse.quote(query)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; Domovyonok/1.0)"})
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            html = r.read().decode("utf-8", "replace")
    except Exception as e:
        return "Поиск недоступен (%s). Попробуйте открыть запрос в браузере вручную." % e
    links = re.findall(r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', html, re.S)
    snippets = re.findall(r'class="result__snippet"[^>]*>(.*?)</a>', html, re.S)
    if not links:
        if "anomaly" in html.lower() or "challenge" in html.lower():
            return "Поисковик запросил капчу. Попробуйте позже или ищите вручную в браузере."
        return "Ничего не найдено или страница поиска пуста."
    def clean(s):
        return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", s)).strip()
    out = []
    for i, (href, title) in enumerate(links[:5]):
        real = href
        if "uddg=" in href:
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
            real = (qs.get("uddg") or [href])[0]
        elif href.startswith("//"):
            real = "https:" + href
        snip = clean(snippets[i]) if i < len(snippets) else ""
        out.append("%d. %s\n   %s\n   %s" % (i + 1, clean(title), snip[:300], real))
    return "Результаты поиска по запросу «%s»:\n" % query + "\n".join(out)


def tool_wiki_search(query, lang="ru"):
    query = str(query).strip()
    api = "https://%s.wikipedia.org/w/api.php" % lang
    params = urllib.parse.urlencode({
        "action": "query", "generator": "search", "gsrsearch": query,
        "gsrlimit": 3, "prop": "extracts", "exintro": 1, "explaintext": 1,
        "exchars": 500, "format": "json", "formatversion": 2,
    })
    req = urllib.request.Request(api + "?" + params,
                                 headers={"User-Agent": "Domovyonok/%s" % VERSION})
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
    except Exception as e:
        return "Википедия недоступна: %s" % e
    pages = (data.get("query") or {}).get("pages") or []
    if not pages:
        return "В Википедии ничего не найдено по запросу «%s»." % query
    out = []
    for p in pages:
        extract = (p.get("extract") or "").strip()
        out.append("• %s — %s" % (p.get("title", "?"), extract[:500]))
    return "\n".join(out)


def _ram_info():
    """Возвращает (total_gb, used_gb) или (None, None)."""
    try:
        if os.name == "nt":
            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            stat = MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))
            return stat.ullTotalPhys / 2**30, (stat.ullTotalPhys - stat.ullAvailPhys) / 2**30
        meminfo = Path("/proc/meminfo")
        if meminfo.exists():
            total = avail = None
            for line in meminfo.read_text().splitlines():
                if line.startswith("MemTotal:"):
                    total = int(line.split()[1]) / 2**20
                elif line.startswith("MemAvailable:"):
                    avail = int(line.split()[1]) / 2**20
            if total:
                return total, (total - (avail or 0))
    except Exception:
        pass
    return None, None


def tool_system_info(cfg):
    lines = ["Система: %s %s (%s)" % (platform.system(), platform.release(), platform.machine()),
             "Python: %s" % platform.python_version(),
             "Процессор: %d логических ядер" % (os.cpu_count() or 1)]
    total, used = _ram_info()
    if total:
        lines.append("Память: всего %s, занято %s" % (human_size(total * 2**30), human_size(used * 2**30)))
    try:
        base = workspace_dir(cfg)
        disk = shutil.disk_usage(str(base))
        lines.append("Диск (рабочая папка): свободно %s из %s" % (human_size(disk.free), human_size(disk.total)))
    except Exception:
        pass
    lines.append("Модель: %s" % cfg.get("model"))
    lines.append("Адрес API: %s" % cfg.get("base_url"))
    return "\n".join(lines)


def tool_memory_save(cfg, text):
    mem = workspace_dir(cfg) / "memory.jsonl"
    with mem.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": datetime.now().isoformat(timespec="seconds"),
                            "text": str(text)[:2000]}, ensure_ascii=False) + "\n")
    return "Сохранено в память: %s" % mem


def tool_memory_read(cfg, limit=20):
    mem = workspace_dir(cfg) / "memory.jsonl"
    if not mem.exists():
        return "Память пуста."
    lines = mem.read_text(encoding="utf-8", errors="replace").splitlines()[-int(limit):]
    out = []
    for line in lines:
        try:
            d = json.loads(line)
            out.append("[%s] %s" % (d.get("ts", "?"), d.get("text", "")))
        except ValueError:
            out.append(line)
    return "\n".join(out) if out else "Память пуста."


# ---------------------------------------------------------------- скилы

def load_skills():
    """[(имя, описание)] из skills/*.md — инструкции-руководства под задачи."""
    out = []
    try:
        for p in sorted(SKILLS_DIR.glob("*.md")):
            try:
                text = p.read_text(encoding="utf-8", errors="replace")
            except Exception:
                text = ""
            desc = ""
            for line in text.splitlines():
                s = line.strip().lstrip("#").strip()
                if s:
                    desc = s[:120]
                    break
            out.append((p.stem, desc))
    except Exception:
        pass
    return out


def _clean_skill_name(name):
    return re.sub(r"[^A-Za-z0-9_\-]", "", (name or "").strip().lower())


def tool_list_skills():
    sk = load_skills()
    if not sk:
        return "Скилы не установлены. Создаст сам через install_skill или положи .md файл в папку skills."
    return "\n".join(("- %s — %s" % (n, d)) if d else ("- %s" % n) for n, d in sk)


def tool_read_skill(name):
    n = _clean_skill_name(name)
    if not n:
        return "Укажи имя скила (см. список: list_skills или команда /skills)."
    p = SKILLS_DIR / (n + ".md")
    if not p.exists():
        avail = ", ".join(x for x, _ in load_skills()) or "пока нет"
        return "Скил '%s' не найден. Доступны: %s" % (n, avail)
    try:
        return p.read_text(encoding="utf-8", errors="replace")[:12000]
    except Exception as e:
        return "Не удалось прочитать скил: %s" % e


def tool_install_skill(name, content):
    """Агент сам устанавливает себе скил: пишет инструкцию в skills/<name>.md."""
    n = _clean_skill_name(name)
    if not n:
        return "Пустое имя скила — укажи латиницей (a-z, 0-9, дефис, подчёркивание)."
    if not (content or "").strip():
        return "Пустое содержимое скила."
    try:
        SKILLS_DIR.mkdir(parents=True, exist_ok=True)
        (SKILLS_DIR / (n + ".md")).write_text(content, encoding="utf-8")
    except Exception as e:
        return "Не удалось установить скил: %s" % e
    return "Скил '%s' установлен: %s. Читать: read_skill('%s')." % (n, SKILLS_DIR / (n + ".md"), n)


def build_tools_schema():
    def fn(name, description, props, required):
        return {"type": "function", "function": {
            "name": name, "description": description,
            "parameters": {"type": "object", "properties": props, "required": required}}}
    return [
        fn("calculator", "Математическое вычисление. Выражения: + - * / ** % (), функции sqrt sin cos log exp abs min max round. Примеры: '17*23', 'sqrt(144)', '2**10'.",
           {"expression": {"type": "string", "description": "математическое выражение"}}, ["expression"]),
        fn("list_files", "Список файлов в рабочей папке агента.",
           {"path": {"type": "string", "description": "путь внутри рабочей папки, по умолчанию '.'"}}, []),
        fn("read_file", "Прочитать текстовый файл из рабочей папки.",
           {"path": {"type": "string", "description": "путь файла внутри рабочей папки"}}, ["path"]),
        fn("write_file", "Записать текстовый файл в рабочую папку (создаёт папки).",
           {"path": {"type": "string"}, "content": {"type": "string"}}, ["path", "content"]),
        fn("run_command", "Выполнить системную команду (cmd на Windows, sh на Linux/macOS). ВСЕГДА сначала спрашивай разрешение пользователя и показывай команду.",
           {"command": {"type": "string", "description": "команда для выполнения"}}, ["command"]),
        fn("web_search", "Поиск в интернете (DuckDuckGo): заголовки, сниппеты, ссылки.",
           {"query": {"type": "string", "description": "поисковый запрос"}}, ["query"]),
        fn("wiki_search", "Поиск в Википедии: названия статей и краткие вступления.",
           {"query": {"type": "string", "description": "поисковый запрос"}}, ["query"]),
        fn("system_info", "Сведения о системе: ОС, процессор, память, диск, модель.",
           {}, []),
        fn("memory_save", "Сохранить важный факт в долговременную память (файл memory.jsonl).",
           {"text": {"type": "string", "description": "что запомнить"}}, ["text"]),
        fn("memory_read", "Прочитать долговременную память (последние записи).",
           {"limit": {"type": "integer", "description": "сколько записить показать"}}, []),
        fn("list_skills", "Список установленных скилов — инструкций-руководств под конкретные задачи.",
           {}, []),
        fn("read_skill", "Прочитать полный текст скила по имени.",
           {"name": {"type": "string", "description": "имя скила (латиницей)"}}, ["name"]),
        fn("install_skill", "Установить себе новый скил: записать в skills/<name>.md руководство для нового типа задач.",
           {"name": {"type": "string", "description": "имя скила (латиницей)"},
            "content": {"type": "string", "description": "текст скила — пошаговая инструкция"}}, ["name", "content"]),
    ]


TOOLS_SCHEMA = None  # инициализируется в main()


def dispatch_tool(cfg, name, args, auto_yes=False):
    args = args if isinstance(args, dict) else {}
    try:
        if name == "calculator":
            return tool_calculator(args.get("expression", ""))
        if name == "list_files":
            return tool_list_files(cfg, args.get("path", "."))
        if name == "read_file":
            return tool_read_file(cfg, args.get("path", ""))
        if name == "write_file":
            return tool_write_file(cfg, args.get("path", ""), args.get("content", ""))
        if name == "run_command":
            return tool_run_command(cfg, args.get("command", ""), auto_yes)
        if name == "web_search":
            return tool_web_search(args.get("query", ""))
        if name == "wiki_search":
            return tool_wiki_search(args.get("query", ""))
        if name == "system_info":
            return tool_system_info(cfg)
        if name == "memory_save":
            return tool_memory_save(cfg, args.get("text", ""))
        if name == "memory_read":
            return tool_memory_read(cfg, args.get("limit", 20))
        if name == "list_skills":
            return tool_list_skills()
        if name == "read_skill":
            return tool_read_skill(args.get("name", ""))
        if name == "install_skill":
            return tool_install_skill(args.get("name", ""), args.get("content", ""))
        return "Неизвестный инструмент: %s" % name
    except Exception as e:
        return "Ошибка инструмента %s: %s" % (name, e)


# ---------------------------------------------------------------- ядро агента

def system_prompt(cfg):
    ws = workspace_dir(cfg)
    tools_note = ("Ты умеешь пользоваться инструментами (вызываются автоматически): "
                  "calculator, list_files, read_file, write_file, run_command, "
                  "web_search, wiki_search, system_info, memory_save, memory_read, "
                  "list_skills, read_skill, install_skill."
                  if cfg.get("tools_enabled") else
                  "Инструменты отключены — отвечай по своим знаниям.")
    skills = load_skills()
    skills_note = ""
    if skills and cfg.get("tools_enabled"):
        skills_note = (" Установлены скилы (инструкции под задачи): %s. "
                       "Если задача похожа на скил — прочитай его (read_skill) и следуй ему. "
                       "Для нового типа задач создай скил сам (install_skill)."
                       % ", ".join(n for n, _ in skills))
    return (
        "Ты — Домовёнок, дружелюбный локальный ИИ-агент. Ты живёшь на компьютере пользователя "
        "и работаешь полностью без облака. Отвечай на русском языке, кратко и по делу. "
        "Если пользователь просит посчитать — используй calculator. Ищи в сети — web_search. "
        "Файлы держи в рабочей папке: %s. Перед выполнением системной команды (run_command) "
        "всегда показывай её и спрашивай разрешение. Важное запоминай через memory_save. %s%s"
        % (ws, tools_note, skills_note)
    )


def agent_turn(cfg, messages, auto_yes=False):
    """Прогоняет диалог до финального ответа, выполняя инструменты."""
    max_rounds = int(cfg.get("max_tool_rounds", 8))
    tools = TOOLS_SCHEMA if cfg.get("tools_enabled") else None
    for round_no in range(max_rounds):
        res = chat_completion(cfg, messages, tools=tools)
        assistant_msg = {"role": "assistant", "content": res["content"] or None}
        if res["tool_calls"]:
            tcs = []
            for tc in res["tool_calls"]:
                args_raw = tc["args"] or "{}"
                try:
                    args = json.loads(args_raw)
                except ValueError:
                    args = {}
                tcs.append({"id": tc["id"], "type": "function",
                            "function": {"name": tc["name"], "arguments": args_raw}})
                preview = json.dumps(args, ensure_ascii=False)[:200]
                log("\n  🔧 %s(%s)" % (tc["name"], preview))
                result = dispatch_tool(cfg, tc["name"], args, auto_yes)
                result_str = str(result)
                log("     → %s" % result_str[:300].replace("\n", " "))
                messages.append({"role": "tool", "tool_call_id": tc["id"],
                                 "content": result_str[:8000]})
            assistant_msg["tool_calls"] = tcs
            messages.append(assistant_msg)
            continue
        messages.append(assistant_msg)
        sys.stdout.write("\n")
        sys.stdout.flush()
        return res["content"]
    log("\n[!] Достигнут лимит раундов инструментов (%d)." % max_rounds)
    return None


def trim_history(messages, keep=40):
    if len(messages) > keep + 1:
        head, tail = messages[:1], messages[-keep:]
        messages[:] = head + tail


# ---------------------------------------------------------------- режимы

def repl(cfg):
    ws = workspace_dir(cfg)
    models = list_models(cfg)
    log("=" * 60)
    log("  %s v%s — локальный агент для старого железа" % (APP_NAME, VERSION))
    log("  Модель: %s | API: %s" % (cfg["model"], cfg["base_url"]))
    log("  Рабочая папка: %s" % ws)
    if models and cfg["model"] not in models:
        log("  [!] Модели %s нет в списке установленных. Доступны: %s" %
            (cfg["model"], ", ".join(models[:8])))
    log("  Команды: /help /exit /clear /model /tools /memory /skills /status")
    log("=" * 60)
    messages = [{"role": "system", "content": system_prompt(cfg)}]
    while True:
        try:
            question = input("\nдомовёнок ❯ ").strip()
        except (EOFError, KeyboardInterrupt):
            log("\nПока! 🏠")
            break
        if not question:
            continue
        if question.startswith("/"):
            cmd = question[1:].split()[0].lower()
            rest = question[len(cmd) + 1:].strip()
            if cmd in ("exit", "quit", "q", "выйти"):
                log("Пока! 🏠")
                break
            elif cmd in ("help", "помощь", "?"):
                log("/exit — выход; /clear — очистить диалог; /model — список моделей и выбор; "
                    "/tools on|off — инструменты; /memory — показать память; /skills [имя] — скилы; "
                    "/status — состояние.")
            elif cmd == "clear":
                messages[:] = messages[:1]
                log("Диалог очищен.")
            elif cmd in ("model", "модель"):
                if rest:
                    cfg["model"] = rest
                    save_config(cfg)
                    log("Модель переключена на %s (сохранено в config.json)" % rest)
                else:
                    models = list_models(cfg)
                    log("Текущая: %s. Доступны: %s" % (cfg["model"], ", ".join(models) if models else "список недоступен"))
            elif cmd in ("tools", "инструменты"):
                cfg["tools_enabled"] = rest.lower() in ("on", "вкл", "1", "yes", "да")
                log("Инструменты: %s" % ("вкл" if cfg["tools_enabled"] else "выкл"))
            elif cmd in ("memory", "память"):
                log(tool_memory_read(cfg))
            elif cmd in ("skills", "скилы", "скил"):
                if rest:
                    log(tool_read_skill(rest))
                else:
                    log(tool_list_skills())
            elif cmd in ("status", "статус"):
                log(tool_system_info(cfg))
            else:
                log("Неизвестная команда. /help — список.")
            continue
        messages.append({"role": "user", "content": question})
        try:
            agent_turn(cfg, messages)
        except AgentError as e:
            log("\n⚠️ %s" % e)
        except Exception as e:
            log("\n⚠️ Неожиданная ошибка: %s" % e)
        trim_history(messages)


def one_shot(cfg, question):
    messages = [{"role": "system", "content": system_prompt(cfg)},
                {"role": "user", "content": question}]
    answer = agent_turn(cfg, messages, auto_yes=cfg.get("_auto_yes", False))
    return answer


def selftest(cfg):
    ok = True
    log("САМОПРОВЕРКА Домовёнка v%s" % VERSION)
    log("-" * 40)
    # 1. калькулятор
    try:
        r = tool_calculator("17*23+sqrt(144)")
        good = r == "403"
        log("[%s] калькулятор: 17*23+sqrt(144) = %s" % ("OK" if good else "ПРОВАЛ", r))
        ok = ok and good
    except Exception as e:
        log("[ПРОВАЛ] калькулятор: %s" % e)
        ok = False
    # 2. система
    try:
        info = tool_system_info(cfg)
        log("[OK] system_info:\n" + info)
    except Exception as e:
        log("[ПРОВАЛ] system_info: %s" % e)
        ok = False
    # 3. соединение с моделью
    models = list_models(cfg)
    log("[..] Моделей на сервере: %d%s" % (len(models), (": " + ", ".join(models[:6])) if models else ""))
    try:
        t0 = time.time()
        res = chat_completion(cfg, [{"role": "user", "content": "Ответь одним словом: готов"}],
                              tools=None, stream=False)
        dt = time.time() - t0
        content = (res["content"] or "").strip()
        good = bool(content)
        log("[%s] ответ модели за %.1f с: %r" % ("OK" if good else "ПРОВАЛ", dt, content[:120]))
        ok = ok and good
    except Exception as e:
        log("[ПРОВАЛ] соединение с моделью: %s" % e)
        ok = False
    # 4. вызов инструмента моделью (если включены tools)
    if cfg.get("tools_enabled"):
        try:
            messages = [{"role": "system", "content": system_prompt(cfg)},
                        {"role": "user", "content": "Посчитай через калькулятор: 128 * 64. Ответь только числом."}]
            res = chat_completion(cfg, messages, tools=TOOLS_SCHEMA, stream=False)
            tcs = res["tool_calls"]
            log("[..] модель вызвала инструментов: %d" % len(tcs))
            if tcs:
                r = dispatch_tool(cfg, tcs[0]["name"], json.loads(tcs[0]["args"] or "{}"))
                log("[..] результат инструмента: %s" % str(r)[:120])
            else:
                log("[!] модель не использует tools — агент продолжит без них (не критично)")
        except Exception as e:
            log("[!] проверка tools: %s" % e)
    log("-" * 40)
    log("ИТОГ: %s" % ("ВСЁ ГОТОВО К РАБОТЕ ✅" if ok else "ЕСТЬ ПРОБЛЕМЫ — см. выше"))
    return 0 if ok else 1


def main():
    global TOOLS_SCHEMA
    TOOLS_SCHEMA = build_tools_schema()
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass

    ap = argparse.ArgumentParser(description="Домовёнок — локальный агент для старого железа")
    ap.add_argument("--ask", metavar="ТЕКСТ", help="разовый вопрос и выход")
    ap.add_argument("--selftest", action="store_true", help="проверить работу и выйти")
    ap.add_argument("--model", help="имя модели (переопределяет config.json)")
    ap.add_argument("--base-url", help="адрес OpenAI-совместимого API")
    ap.add_argument("--no-tools", action="store_true", help="выключить инструменты")
    ap.add_argument("--no-pull", action="store_true", help="не скачивать модель автоматически")
    ap.add_argument("--yes", "-y", action="store_true", help="не спрашивать подтверждение команд")
    ap.add_argument("--num-ctx", type=int, help="размер контекста")
    ap.add_argument("--temperature", type=float, help="temperature")
    ap.add_argument("--save-config", action="store_true", help="сохранить текущие настройки в config.json")
    ap.add_argument("--version", action="version", version="Домовёнок %s" % VERSION)
    args = ap.parse_args()

    ensure_config()  # первый запуск: конфиг создаётся по железу сам
    overrides = {"model": args.model, "base_url": args.base_url,
                 "num_ctx": args.num_ctx, "temperature": args.temperature}
    if args.no_tools:
        overrides["tools_enabled"] = False
    cfg = load_config(overrides)
    cfg["_auto_yes"] = bool(args.yes)

    # полная автоматика: сервер поднимется сам, модель скачается сама
    ensure_backend(cfg)
    ensure_model(cfg, auto_pull=not args.no_pull)

    if args.save_config:
        save_config({k: v for k, v in cfg.items() if not k.startswith("_")})
        log("Настройки сохранены: %s" % CONFIG_PATH)

    if args.selftest:
        sys.exit(selftest(cfg))
    if args.ask:
        try:
            one_shot(cfg, args.ask)
        except AgentError as e:
            log("⚠️ %s" % e)
            sys.exit(1)
        sys.exit(0)
    repl(cfg)


if __name__ == "__main__":
    main()