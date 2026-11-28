"""Запуск чужого кода с ограничениями по времени и памяти.

ВАЖНО: это "лёгкая" песочница (подпроцесс + rlimit на Linux/macOS).
Для настоящей изоляции запускайте сервер в Docker без сети
(или оберните запуск в nsjail / bubblewrap) — см. README.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import psutil
from dataclasses import dataclass
from pathlib import Path

from .config import settings

class CompileError(Exception):
    pass


class UnsupportedLanguage(Exception):
    pass


@dataclass
class RunResult:
    status: str            # ok | re | tle
    stdout: str = ""
    stderr: str = ""
    returncode: int = 0
    time_ms: int = 0
    observed_peak_rss_bytes: int = 0


@dataclass(frozen=True)
class Lang:
    ext: str
    run: tuple
    compile: tuple | None = None
    filename: str = "main"
    limit_memory: bool = True     # JVM/Go/Node резервируют много виртуальной памяти


# Чтобы добавить язык — добавьте строку сюда. {src} {out} {dir} подставляются автоматически.
LANGS: dict[str, Lang] = {
    "python": Lang("py", run=(sys.executable, "{src}")),
    "cpp": Lang("cpp", compile=(settings.cpp_compiler, *settings.cpp_flags, "-o", "{out}", "{src}"), run=("{out}",)),
    "java": Lang("java", filename="Main", compile=("javac", "{src}"),
                 run=("java", "-Xss64m", "-cp", "{dir}", "Main"), limit_memory=False),
    "js": Lang("js", run=("node", "{src}"), limit_memory=False),
    "go": Lang("go", compile=("go", "build", "-o", "{out}", "{src}"), run=("{out}",), limit_memory=False),
}


def _fmt(cmd: tuple, **kw) -> list[str]:
    return [part.format(**kw) for part in cmd]


def _clean_env() -> dict[str, str]:
    keep = ("PATH", "SYSTEMROOT", "TEMP", "TMP", "HOME", "JAVA_HOME", "GOCACHE", "GOPATH")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env["PYTHONIOENCODING"] = "utf-8"
    return env


# Лимиты через ulimit включены только на Linux (там они реально работают, и там будет Docker).
# На macOS ulimit ведёт себя иначе (может зависать запуск), поэтому там — без лимитов.
# Переопределить: SANDBOX_LIMITS=on|off
LIMITS_ENABLED = {"on": True, "off": False}.get(os.getenv("SANDBOX_LIMITS", "").lower(),
                                                sys.platform.startswith("linux"))


def _wrap_with_limits(cmd: list[str], memory_mb: int | None) -> list[str]:
    """Лимиты через `sh -c 'ulimit ...; exec prog'`, а НЕ через preexec_fn:
    preexec_fn небезопасен в многопоточной программе (на macOS после сетевых запросов
    дочерний процесс может падать). Лимиты, которые система не поддерживает
    (например ulimit -v на macOS), молча пропускаются."""
    if not LIMITS_ENABLED or os.name != "posix" or not os.path.exists("/bin/sh"):
        return cmd
    parts = ["ulimit -c 0 2>/dev/null", f"ulimit -f {max(settings.max_output_bytes // 512, 1)} 2>/dev/null"]
    if memory_mb:
        parts.append(f"ulimit -v {memory_mb * 1024} 2>/dev/null")
    script = "; ".join(parts) + '; exec "$@"'
    return ["/bin/sh", "-c", script, "sh"] + cmd


class Program:
    """Готовая к запуску программа (после компиляции, если она нужна)."""

    def __init__(self, cmd: list[str], workdir: Path, memory_mb: int | None):
        self.cmd = cmd
        self.workdir = workdir
        self.memory_mb = memory_mb

    def run(self, stdin: str = "", timeout_s: float = 2.0, args: tuple = ()) -> RunResult:
        t0 = time.perf_counter()
        cap = settings.max_output_bytes
        # stdout пишем во временный файл: так работает RLIMIT_FSIZE и нет молчаливой обрезки
        with tempfile.TemporaryFile() as out_f, tempfile.TemporaryFile() as err_f:
            try:
                p = subprocess.Popen(
                    _wrap_with_limits(self.cmd + [str(a) for a in args], self.memory_mb),
                    stdin=subprocess.PIPE,
                    stdout=out_f,
                    stderr=err_f,
                    cwd=self.workdir,
                    env=_clean_env(),
                    start_new_session=os.name == "posix",
                )
            except (OSError, subprocess.SubprocessError) as e:
                return RunResult("re", stderr=f"cannot start: {e}", returncode=-1)

            stopped = threading.Event()
            memory_exceeded, output_exceeded = threading.Event(), threading.Event()
            peak = [0]
            monitor_errors = []

            def kill_group():
                if p.poll() is not None:
                    return
                try:
                    if os.name == "posix":
                        os.killpg(p.pid, signal.SIGKILL)
                    else:
                        process = psutil.Process(p.pid)
                        for child in process.children(recursive=True):
                            child.kill()
                        p.kill()
                except (ProcessLookupError, psutil.NoSuchProcess):
                    pass
                except PermissionError:
                    # A very short-lived macOS child can exit between poll() and
                    # killpg(); direct child termination is also a safe fallback.
                    try:
                        if p.poll() is None:
                            process = psutil.Process(p.pid)
                            for child in process.children(recursive=True):
                                try:
                                    child.kill()
                                except psutil.NoSuchProcess:
                                    pass
                            p.kill()
                    except (ProcessLookupError, psutil.NoSuchProcess):
                        pass

            def monitor():
                try:
                    process = psutil.Process(p.pid)
                    while not stopped.is_set():
                        try:
                            rss = process.memory_info().rss
                            for child in process.children(recursive=True):
                                try:
                                    rss += child.memory_info().rss
                                except psutil.NoSuchProcess:
                                    pass
                            peak[0] = max(peak[0], rss)
                            if self.memory_mb and rss > self.memory_mb * 1024 * 1024:
                                memory_exceeded.set()
                                kill_group()
                                return
                            if os.fstat(out_f.fileno()).st_size > cap or os.fstat(err_f.fileno()).st_size > cap:
                                output_exceeded.set()
                                kill_group()
                                return
                        except (psutil.NoSuchProcess, psutil.ZombieProcess):
                            return
                        if stopped.wait(0.01):
                            return
                except (psutil.NoSuchProcess, psutil.ZombieProcess):
                    return
                except Exception as error:
                    monitor_errors.append(error)
                    kill_group()

            watcher = threading.Thread(target=monitor, daemon=True)
            watcher.start()
            timed_out = False
            try:
                p.communicate(stdin.encode("utf-8"), timeout=timeout_s)
            except subprocess.TimeoutExpired:
                timed_out = True
                kill_group()
                p.communicate()
            finally:
                stopped.set()
                watcher.join()
            if monitor_errors:
                raise RuntimeError(f"Resource monitor failed: {monitor_errors[0]}")

            ms = int((time.perf_counter() - t0) * 1000)
            out_f.seek(0)
            raw = out_f.read(cap + 1)
            err_f.seek(0, os.SEEK_END)
            err_size = err_f.tell()
            err_f.seek(max(0, err_size - 20_000))
            err = err_f.read().decode("utf-8", "replace")

        if memory_exceeded.is_set():
            return RunResult("re", "", "memory limit exceeded", p.returncode, ms, peak[0])
        if output_exceeded.is_set() or len(raw) > cap or err_size > cap or (os.name == "posix" and p.returncode in (-25, 153)):
            return RunResult("re", "", "output limit exceeded", p.returncode, ms, peak[0])
        if timed_out:
            return RunResult("tle", time_ms=ms, observed_peak_rss_bytes=peak[0])
        return RunResult("ok" if p.returncode == 0 else "re", raw.decode("utf-8", "replace"), err, p.returncode, ms, peak[0])


def build(lang_name: str, code: str, workdir: Path, tag: str = "prog", memory_mb: int | None = None) -> Program:
    """Сохраняет код, при необходимости компилирует, возвращает Program."""
    lang = LANGS.get(lang_name)
    if lang is None:
        raise UnsupportedLanguage(f"Язык «{lang_name}» пока не поддерживается песочницей")

    d = workdir / tag
    d.mkdir(parents=True, exist_ok=True)
    src = d / f"{lang.filename}.{lang.ext}"
    src.write_text(code, encoding="utf-8")
    out = d / ("prog.exe" if os.name == "nt" else "prog")
    fmt = dict(src=str(src), out=str(out), dir=str(d))

    if lang.compile:
        try:
            c = subprocess.run(_fmt(lang.compile, **fmt), capture_output=True, cwd=d,
                               timeout=settings.compile_timeout_s, env=_clean_env())
        except FileNotFoundError:
            raise UnsupportedLanguage(f"На сервере не найден компилятор для «{lang_name}»")
        except subprocess.TimeoutExpired:
            raise CompileError("Превышено время компиляции")
        if c.returncode != 0:
            raise CompileError(c.stderr.decode("utf-8", "replace")[-3000:])

    return Program(_fmt(lang.run, **fmt), d, (memory_mb or settings.run_memory_mb) if lang.limit_memory else None)
