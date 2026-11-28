"""Ядро агента: конвейер шагов поиска контртеста.

Чтобы подстроить под ТЗ:
  * поменять/добавить шаг  -> класс Step + список default_pipeline()
  * поменять сравнение     -> checker.py
  * поменять промпты       -> prompts.py
  * сменить модель         -> .env (LLM_PROVIDER)
"""
from __future__ import annotations

import ast
import asyncio
import copy
import hashlib
import html
import json
import itertools
import math
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Awaitable, Callable, Optional

from . import prompts, sandbox
from .checker import CHECKER_MODES, check_output, tournament_input, tournament_valid, file_manager_costs
from .config import settings
from .llm import LLM, LLMError, LLMQuotaError, extract_json
from .preparation import PreparationCache, PreparedTask


PREVIEW_CHARS = 3000      # во фронтенд уходит только превью; полный тест — GET /api/jobs/{id}/test


class AgentError(Exception):
    """Понятная пользователю ошибка (не компилируется код, LLM недоступна и т.п.)."""


class Cancelled(Exception):
    pass


class QuotaExceeded(Exception):
    pass


@dataclass
class Attempt:
    name: str
    kind: str            # hypothesis | stress
    status: str          # no_diff | wa | re | tle | invalid | no_ref | error
    detail: str = ""


@dataclass
class Found:
    verdict: str         # WA | RE | TLE
    input: str
    expected: str
    actual: str
    explanation: str = ""
    unvalidated: bool = False      # найден без валидатора (низкая уверенность)


@dataclass
class Evaluation:
    kind: str            # invalid | no_ref | no_diff | wa | re | tle
    expected: str = ""
    actual: str = ""
    unvalidated: bool = False


def safe_html(text: str) -> str:
    """Экранирует всё, кроме безопасных <code> и <sup> (фронтенд вставляет объяснение как HTML)."""
    escaped = html.escape(text, quote=False)
    return re.sub(r"&lt;(/?)(code|sup)&gt;", r"<\1\2>", escaped)


_ESC = re.compile(r'\\([nrt"\'\\])')
_ESC_MAP = {"n": "\n", "r": "\r", "t": "\t", '"': '"', "'": "'", "\\": "\\"}
_FENCE = re.compile(r"^\s*```[a-zA-Z0-9]*\s*\n?|\n?\s*```\s*$")


def _parses(code: str) -> bool:
    try:
        ast.parse(code)
        return True
    except (SyntaxError, ValueError):
        return False


def fix_escaped_code(code: str) -> str:
    """Чинит типичные дефекты кода от LLM: обёртка ```python```, а главное — двойное экранирование
    (в коде литеральные \\n вместо переводов строк -> синтаксическая ошибка, валидатор отбраковывает всё).
    Меняем код только если он не компилируется, а исправленный — компилируется."""
    if _parses(code):
        return code
    candidates = [_FENCE.sub("", code)]
    for base in list(candidates) + [code]:
        if "\\n" in base:
            candidates.append(_ESC.sub(lambda m: _ESC_MAP[m.group(1)], base))
    for c in candidates:
        if _parses(c):
            return c
    return code


_HARDEN = r'''import sys, threading, traceback
sys.setrecursionlimit(1 << 20)
try:
    threading.stack_size(256 * 1024 * 1024)
except Exception:
    pass
_SRC = %r
_failed = []
def _run():
    try:
        exec(compile(_SRC, "<reference>", "exec"), {"__name__": "__main__"})
    except SystemExit as e:
        if e.code not in (None, 0):
            _failed.append(1)
    except BaseException:
        traceback.print_exc()
        _failed.append(1)
_t = threading.Thread(target=_run)
_t.start()
_t.join()
sys.stdout.flush()
sys.exit(1 if _failed else 0)
'''


_TRACER = r'''import sys
_SRC = %r
_L = _SRC.split("\n")
_last = []
def _tr(frame, event, arg):
    if frame.f_code.co_filename != "<validator>":
        return None
    if event == "line":
        _last.append(frame.f_lineno)
        del _last[:-5]
    return _tr
_code, _err = 0, ""
sys.settrace(_tr)
try:
    exec(compile(_SRC, "<validator>", "exec"), {"__name__": "__main__"})
except SystemExit as e:
    _code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
except BaseException as e:
    _code, _err = 1, repr(e)[:200]
finally:
    sys.settrace(None)
sys.stderr.write("\n@@TRACE@@" + " || ".join(str(n) + ": " + _L[n - 1].strip() for n in _last if 0 < n <= len(_L)) + "\n")
if _err:
    sys.stderr.write("@@ERR@@" + _err + "\n")
sys.exit(_code)
'''


def harden_python(code: str) -> str:
    """Эталон от LLM часто рекурсивный и падает на глубоких тестах (цепочка из 10^5 вершин).
    Запускаем его в потоке с большим стеком и лимитом рекурсии, чтобы не отбрасывать валидные контртесты."""
    return _HARDEN % code


class Context:
    def __init__(self, *, language: str, statement: str, code: str, llm: LLM, workdir: Path,
                 emit: Callable[[dict], Awaitable[None]], is_cancelled: Callable[[], bool] = lambda: False,
                 reference_code: str | None = None, reference_language: str | None = None,
                 checker: str | None = None, time_limit_s: float | None = None,
                 multiple_answers: bool | None = None,
                 validator_code: str | None = None,
                 exhaustive_bounds: list[list[int]] | None = None,
                 tle_threshold_s: float | None = None,
                 preparation_cache: PreparationCache | None = None):
        self.language, self.statement, self.code = language, statement, code
        self.llm, self.workdir = llm, workdir
        self._emit, self._is_cancelled = emit, is_cancelled
        if (reference_code is None) != (reference_language is None):
            raise AgentError("reference_code и reference_language нужно передавать вместе")
        self.reference_code, self.reference_language = reference_code, reference_language
        self.checker_override, self.time_limit_override = checker, time_limit_s
        self.multiple_answers_override = multiple_answers
        self.validator_code_override = validator_code
        self.exhaustive_bounds = exhaustive_bounds
        self.tle_threshold_override = tle_threshold_s
        self.preparation_cache = preparation_cache
        self.verified = False

        self.t0 = time.monotonic()
        self.spec: dict = {}
        self.hypotheses: list[dict] = []
        self.validator = self.reference = self.buggy = None
        self.attempts: list[Attempt] = []
        self.tests_run = 0
        self.invalid_count = 0                 # сколько тестов отбраковал валидатор
        self.invalid_samples: list[str] = []   # примеры отбракованных тестов (для починки валидатора)
        self.repairs = 0
        self.gen_repairs = 0
        self.unvalidated = False               # режим «без валидатора» (если его не удалось починить)
        self.first_rejected: list[str] = []
        self.invalid_full: list[str] = []      # небольшие отбракованные тесты целиком (для трассировки валидатора)
        self.llm_seconds = 0.0
        self.logs: list[str] = []
        self.found: Optional[Found] = None

    # ---------- служебное ----------
    async def emit(self, type_: str, **data) -> None:
        await self._emit({"type": type_, **data})

    async def log(self, text: str) -> None:
        self.logs.append(text)
        await self.emit("log", text=text)

    def debug(self) -> dict:
        """Всё, что нужно для разбора неудачи: код валидатора/эталона, отбракованные тесты, гипотезы, логи."""
        return {"constraints": self.spec.get("constraints"), "time_limit_s": self.spec.get("time_limit_s"),
                "validator_code": str(self.spec.get("validator_code", ""))[:3000],
                "reference_code": str(self.spec.get("reference_code", ""))[:3000],
                "rejected_samples": self.first_rejected,
                "hypotheses": [{"name": h.get("name"), "kind": h.get("kind"), "content": str(h.get("content"))[:300]}
                               for h in self.hypotheses],
                "reference_source": "provided" if self.reference_code is not None else "generated",
                "reference_language": self.reference_language or "python",
                "checker": self.spec.get("checker"),
                "llm_seconds": round(self.llm_seconds, 1),
                "logs": self.logs}

    def check_cancel(self) -> None:
        if self._is_cancelled():
            raise Cancelled()

    def out_of_time(self) -> bool:
        return time.monotonic() - self.t0 > settings.job_timeout_s

    @property
    def time_limit(self) -> float:
        tl = float(self.spec.get("time_limit_s") or settings.default_time_limit_s)
        return min(max(tl, settings.min_time_limit_s), 10.0)

    @property
    def tle_timeout(self) -> float:
        """Сколько реально ждём решение. Ложный TLE хуже пропущенного: берём запас."""
        if self.tle_threshold_override is not None:
            return self.tle_threshold_override
        return self.time_limit * settings.tle_factor + settings.tle_grace_s

    async def run(self, prog, stdin: str, timeout: float, args: tuple = ()) -> sandbox.RunResult:
        return await asyncio.to_thread(prog.run, stdin, timeout, args)

    async def build(self, lang: str, code: str, tag: str, memory_mb: int | None = None) -> sandbox.Program:
        if lang == "python" and tag != "buggy":          # код от LLM (валидатор, эталон, генераторы)
            fixed = fix_escaped_code(code)
            if fixed != code:
                await self.log(f"Код «{tag}» от LLM был испорчен экранированием/обёрткой — исправлено автоматически")
            code = fixed
        return await asyncio.to_thread(sandbox.build, lang, code, self.workdir, tag, memory_mb)

    async def ask_json(self, prompt: str, required: tuple = ()) -> dict:
        last: Exception | None = None
        for _ in range(settings.llm_retries + 1):
            self.check_cancel()
            try:
                t0 = time.monotonic()
                text = await self.llm.complete(prompt, prompts.SYSTEM)
                self.llm_seconds += time.monotonic() - t0
                data = extract_json(text)
                if isinstance(data, dict) and all(k in data for k in required):
                    return data
                last = LLMError(f"в ответе нет полей {required}")
            except LLMQuotaError as e:
                raise QuotaExceeded("Квота Qwen исчерпана (insufficient_quota); поиск через модель остановлен") from e
            except LLMError as e:
                last = e
        raise AgentError(f"Не удалось получить ответ от LLM: {last}")

    async def build_validator(self, code: str, tag: str) -> sandbox.Program:
        """Валидатор тоже запускаем усиленным: рекурсивная проверка дерева падала бы на цепочке из 10^5 вершин."""
        return await self.build("python", harden_python(fix_escaped_code(str(code))), tag, memory_mb=1024)

    async def trace_rejection(self, inp: str) -> str:
        """Последние выполненные строки валидатора перед отказом: показывает, КАКОЕ условие забраковало тест."""
        try:
            prog = await self.build("python", _TRACER % str(self.spec.get("validator_code", "")),
                                    f"validator_trace{self.repairs}", memory_mb=1024)
            r = await self.run(prog, inp, 10.0)
        except Exception as e:                      # диагностика не должна ронять агента
            return f"(трассировка недоступна: {e})"
        m = re.search(r"@@TRACE@@(.*)", r.stderr)
        err = re.search(r"@@ERR@@(.*)", r.stderr)
        out = (m.group(1).strip() if m else "") or "(пусто)"
        return out[:600] + (f"  | исключение: {err.group(1).strip()}" if err else "")

    async def repair_validator(self) -> bool:
        """Если валидатор отбраковал ВСЕ тесты — показываем LLM, на какой строке он отказал и что на этих тестах
        делает независимый эталон, и просим решить, кто ошибся (не более 2 раз за задачу)."""
        if self.repairs >= 2 or not self.invalid_samples:
            return False
        self.repairs += 1
        try:
            evidence = []
            for inp in (self.invalid_full or self.invalid_samples)[:3]:
                trace = await self.trace_rejection(inp)
                ref = await self.run(self.reference, inp, settings.reference_timeout_s)
                ref_text = (f"принял тест и вывел: {ref.stdout.strip()[:60]!r}" if ref.status == "ok"
                            else f"не справился ({ref.status})")
                toks = inp.split()
                stats = (f"{len(toks)} whitespace-separated tokens, {len(inp.strip().splitlines())} lines, "
                         f"first token {toks[0] if toks else None!r}")
                evidence.append({"test": inp[:400], "trace": trace, "reference": ref_text, "stats": stats})
            data = await self.ask_json(
                prompts.fix_validator(self.statement, str(self.spec.get("validator_code", "")), evidence,
                                      attempt=self.repairs),
                ("verdict",))
            if data["verdict"] != "validator_was_wrong" or not data.get("validator_code"):
                await self.log("Валидатор подтверждён: отбракованные тесты действительно нарушают условие")
                return False
            code = fix_escaped_code(str(data["validator_code"]))
            self.validator = await self.build_validator(code, f"validator_fixed{self.repairs}")
            self.spec["validator_code"] = code
            self.invalid_samples, self.invalid_full = [], []
            await self.log("Валидатор исправлен: он отбраковывал допустимые тесты")
            return True
        except (AgentError, sandbox.CompileError) as e:
            await self.log(f"Не удалось исправить валидатор: {e}")
            return False

    async def repair_generator(self, code: str, rejected: list[str]) -> str | None:
        """Валидатор прав, а генератор случайных тестов выдаёт недопустимые тесты: показываем LLM, где именно
        валидатор их отклонил, и просим исправить генератор (один раз за задачу)."""
        if self.gen_repairs >= 1 or not rejected:
            return None
        self.gen_repairs += 1
        try:
            evidence = [{"test": t[:400], "trace": await self.trace_rejection(t)} for t in rejected[:3]]
            data = await self.ask_json(prompts.fix_generator(self.statement, code, evidence), ("generator_code",))
            return fix_escaped_code(str(data["generator_code"]))
        except AgentError as e:
            await self.log(f"Не удалось исправить генератор: {e}")
            return None

    # ---------- проверка одного теста ----------
    async def evaluate(self, inp: str) -> Evaluation:
        v = await self.run(self.validator, inp, 5.0)
        unvalidated = False
        if v.status != "ok":
            self.invalid_count += 1
            if len(self.invalid_samples) < 3:
                self.invalid_samples.append(inp[:400])
            if len(self.first_rejected) < 3:
                self.first_rejected.append(inp[:400])
            if len(self.invalid_full) < 3 and len(inp) <= 5000:
                self.invalid_full.append(inp)
            if not self.unvalidated:
                return Evaluation("invalid")
            unvalidated = True                      # режим без валидатора: ниже требуем, чтобы эталон принял тест

        ref = await self.run(self.reference, inp, settings.reference_timeout_s)
        # A crashing/timing-out oracle cannot confirm ANY countertest verdict.
        if ref.status != "ok":
            return Evaluation("no_ref")
        mode = self.spec.get("checker", "tokens")
        if mode == "tournament":
            if tournament_input(inp) is None:
                return Evaluation("invalid")
            if not tournament_valid(inp, ref.stdout):
                return Evaluation("no_ref")
        if mode == "file_manager" and file_manager_costs(inp, ref.stdout) is None:
            return Evaluation("no_ref")
        bug = await self.run(self.buggy, inp, self.tle_timeout)
        if bug.status == "tle":                       # подтверждаем повторным прогоном (шум системы)
            bug = await self.run(self.buggy, inp, self.tle_timeout)
            await self.log(f"Превышено {self.tle_timeout:.1f} с (лимит из условия {self.time_limit:.1f} с); "
                           f"повтор: {'TLE' if bug.status == 'tle' else 'уложилось'}")
        self.tests_run += 1
        expected = ref.stdout

        if bug.status == "tle":
            return Evaluation("tle", expected, "", unvalidated)
        if bug.status == "re":
            tail = bug.stderr.strip()[-300:]
            return Evaluation("re", expected, f"exit code {bug.returncode}\n{tail}".strip(), unvalidated)
        if self.spec.get("multiple_answers") and mode not in ("tournament", "file_manager"):
            return Evaluation("no_diff")
        if not check_output(inp, ref.stdout, bug.stdout, mode,
                            float(self.spec.get("float_eps", settings.checker_float_eps))):
            return Evaluation("wa", ref.stdout, bug.stdout, unvalidated)
        return Evaluation("no_diff")

    async def try_test(self, name: str, kind: str, inp: str, record: bool = True) -> bool:
        ev = await self.evaluate(inp)
        if record:
            self.attempts.append(Attempt(name, kind, ev.kind))
        if ev.kind in ("wa", "re", "tle"):
            self.found = Found(ev.kind.upper(), inp, ev.expected.strip(), ev.actual.strip(), unvalidated=ev.unvalidated)
            return True
        return False

    # ---------- итог ----------
    def result(self) -> dict:
        f = self.found
        checked = [{"name": a.name, "ok": a.status in ("no_diff", "no_ref")}
                   for a in self.attempts if a.status not in ("invalid", "error")]
        return {
            "status": "found" if f else "not_found",
            "found": bool(f),
            "verdict": f.verdict if f else "OK",
            "input": (f.input[:PREVIEW_CHARS] + "\n…") if f and len(f.input) > PREVIEW_CHARS else (f.input if f else ""),
            "inputTruncated": bool(f and len(f.input) > PREVIEW_CHARS),
            "inputSize": len(f.input) if f else 0,
            "inputBytes": len(f.input.encode("utf-8")) if f else 0,
            "inputSha256": hashlib.sha256(f.input.encode("utf-8")).hexdigest() if f else None,
            "verified": bool(f and self.verified and not f.unvalidated),
            "referenceSource": "provided" if self.reference_code is not None else "generated",
            "expected": f.expected if f else "",
            "actual": f.actual if f else "",
            "explanation": safe_html(f.explanation) if f else "",
            "attempts": [asdict(a) for a in self.attempts],
            "checked": checked,
            "tests": self.tests_run,
            "invalidTests": self.invalid_count,
            "llmSeconds": round(self.llm_seconds, 1),
            "unvalidated": bool(f and f.unvalidated),
            "timeMs": int((time.monotonic() - self.t0) * 1000),
        }


# =====================  ШАГИ  =====================
class Step:
    name = ""
    runs_when_found = False

    async def run(self, ctx: Context) -> None:
        raise NotImplementedError


class ParseStep(Step):
    name = "Разбор условия и ограничений"

    async def run(self, ctx: Context) -> None:
        try:                       # сначала дешёвая проверка: решение вообще собирается?
            ctx.buggy = await ctx.build(ctx.language, ctx.code, "buggy")
        except sandbox.CompileError as e:
            raise AgentError(f"Решение не компилируется:\n{e}")
        except sandbox.UnsupportedLanguage as e:
            raise AgentError(str(e))

        key_data = {"version": 3, "prompt": prompts.spec(ctx.statement, ctx.reference_code is not None),
                    "reference_code": ctx.reference_code, "reference_language": ctx.reference_language,
                    "checker": ctx.checker_override, "time_limit_s": ctx.time_limit_override,
                    "multiple_answers": ctx.multiple_answers_override,
                    "validator_code": ctx.validator_code_override,
                    "exhaustive_bounds": ctx.exhaustive_bounds,
                    "tle_threshold_s": ctx.tle_threshold_override,
                    "llm": type(ctx.llm).__module__ + "." + type(ctx.llm).__qualname__,
                    "provider": settings.llm_provider, "model": settings.llm_model,
                    "base_url": settings.llm_base_url,
                    "compiler": settings.cpp_compiler, "cpp_flags": settings.cpp_flags}
        key = hashlib.sha256(json.dumps(key_data, sort_keys=True).encode()).hexdigest()

        async def prepare(folder: Path, saved: dict | None) -> PreparedTask:
            data = copy.deepcopy(saved) if saved is not None else await self._spec(ctx)
            self._validate_spec(data)
            if ctx.reference_code is None and (not isinstance(data.get("reference_code"), str)
                                                or not data["reference_code"].strip()):
                raise AgentError("Некорректный reference_code в спецификации")
            validator_code = harden_python(fix_escaped_code(str(data["validator_code"])))
            ref_lang = ctx.reference_language or "python"
            ref_code = ctx.reference_code if ctx.reference_code is not None else harden_python(data["reference_code"])
            try:
                validator = await asyncio.to_thread(sandbox.build, "python", validator_code, folder, "validator", 1024)
                reference = await asyncio.to_thread(sandbox.build, ref_lang, ref_code, folder, "reference",
                                                    settings.run_memory_mb if ctx.reference_code is not None else 1024)
            except (sandbox.CompileError, sandbox.UnsupportedLanguage) as e:
                raise AgentError(f"Не удалось собрать валидатор/эталон: {e}") from e
            return PreparedTask(data, validator, reference)

        if ctx.preparation_cache is not None:
            prepared = await ctx.preparation_cache.get(key, prepare)
        else:
            prepared = await prepare(ctx.workdir / "prepared", None)
        # Repairs remain local to a solution and cannot poison another job's validator.
        ctx.spec = copy.deepcopy(prepared.spec)
        if ctx.exhaustive_bounds is not None:
            ctx.spec["exhaustive_bounds"] = copy.deepcopy(ctx.exhaustive_bounds)
        ctx.validator, ctx.reference = prepared.validator, prepared.reference
        await ctx.log(f"Эталон: {'авторский' if ctx.reference_code is not None else 'от LLM'}; "
                      f"язык: {ctx.reference_language or 'python'}; checker: {ctx.spec.get('checker')}")
        await ctx.log(f"Ограничения: {ctx.spec.get('constraints', '—')}")
        await ctx.log(f"Лимит времени: {ctx.time_limit:.1f} с; TLE фиксируем после {ctx.tle_timeout:.1f} с")

    @staticmethod
    def _validate_spec(data: dict) -> None:
        if not isinstance(data.get("validator_code"), str) or not data["validator_code"].strip():
            raise AgentError("Некорректный validator_code в спецификации")
        if data.get("checker", "tokens") not in CHECKER_MODES:
            raise AgentError("Неизвестный checker в спецификации задачи")
        for name, default in (("time_limit_s", settings.default_time_limit_s),
                              ("float_eps", settings.checker_float_eps)):
            try:
                value = float(data.get(name, default))
            except (TypeError, ValueError) as e:
                raise AgentError(f"Некорректное поле {name}") from e
            if not math.isfinite(value) or value < 0 or (name == "time_limit_s" and value == 0):
                raise AgentError(f"Некорректное поле {name}")
            data[name] = value
        if not isinstance(data.get("multiple_answers", False), bool):
            raise AgentError("multiple_answers должен быть boolean")

    async def _spec(self, ctx: Context) -> dict:
        if (ctx.validator_code_override is not None and ctx.reference_code is not None
                and ctx.checker_override is not None and ctx.time_limit_override is not None
                and ctx.multiple_answers_override is not None):
            if not _parses(ctx.validator_code_override):
                raise AgentError("Переданный validator_code содержит синтаксическую ошибку")
            return {"validator_code": ctx.validator_code_override, "checker": ctx.checker_override,
                    "time_limit_s": ctx.time_limit_override, "multiple_answers": ctx.multiple_answers_override,
                    "constraints": "Caller-supplied input validator; use the explicit bounds in the statement"}
        data = None
        keys = ("validator_code",) if ctx.reference_code is not None else ("validator_code", "reference_code")
        for _ in range(3):
            cand = await ctx.ask_json(prompts.spec(ctx.statement, ctx.reference_code is not None), keys)
            if any(not isinstance(cand.get(key), str) or not cand[key].strip() for key in keys):
                await ctx.log("LLM вернула пустой или некорректный код — запрашиваем заново")
                continue
            if ctx.reference_code is not None:
                cand.pop("reference_code", None)
            for key in keys:
                fixed = fix_escaped_code(str(cand[key]))
                if fixed != str(cand[key]):
                    await ctx.log(f"Поле {key}: код исправлен (экранирование/обёртка)")
                cand[key] = fixed
            if all(_parses(cand[key]) for key in keys):
                data = cand
                break
            await ctx.log("LLM вернула код с синтаксической ошибкой — запрашиваем заново")
        if data is None:
            raise AgentError("LLM не смогла выдать синтаксически корректные валидатор и эталон")
        if ctx.checker_override is not None:
            data["checker"] = ctx.checker_override
        if ctx.time_limit_override is not None:
            data["time_limit_s"] = ctx.time_limit_override
        if ctx.multiple_answers_override is not None:
            data["multiple_answers"] = ctx.multiple_answers_override
        if ctx.validator_code_override is not None:
            if not _parses(ctx.validator_code_override):
                raise AgentError("Переданный validator_code содержит синтаксическую ошибку")
            data["validator_code"] = ctx.validator_code_override
        if data.get("checker") == "tournament":
            data["multiple_answers"] = True
        return data


class AnalyzeStep(Step):
    name = "Статический анализ решения"

    async def run(self, ctx: Context) -> None:
        try:
            data = await ctx.ask_json(
                prompts.hypotheses(ctx.statement, ctx.code, ctx.language, settings.max_hypotheses,
                                   ctx.reference_code, ctx.reference_language),
                ("hypotheses",))
            ctx.hypotheses = [h for h in data["hypotheses"] if isinstance(h, dict) and h.get("content")]
            ctx.hypotheses = ctx.hypotheses[: settings.max_hypotheses]
        except AgentError as e:
            await ctx.log(f"Гипотезы не получены ({e}); полагаемся на стресс-тесты")
        await ctx.log(f"Гипотез об ошибке: {len(ctx.hypotheses)}")


class HypothesisStep(Step):
    name = "Генерация граничных случаев"

    async def run(self, ctx: Context) -> None:
        await self._pass(ctx)
        # ни один тест не прошёл валидатор -> возможно, ошибся сам валидатор: чиним; если не вышло — (опционально) идём без него
        if not ctx.found and ctx.tests_run == 0 and ctx.invalid_count:
            again = await ctx.repair_validator()
            if not again and getattr(settings, "allow_unvalidated", False) and not ctx.unvalidated:
                ctx.unvalidated = True
                await ctx.log("Валидатор не удалось починить: продолжаем без него (низкая уверенность)")
                again = True
            if again:
                ctx.attempts = [a for a in ctx.attempts if a.status != "invalid"]
                await self._pass(ctx)
        if not ctx.found:
            await self._max_pass(ctx)

    async def _max_pass(self, ctx: Context) -> None:
        """Отдельный запрос про тесты МАКСИМАЛЬНОГО размера с худшей структурой (цепочка, звезда, все равны...):
        именно они ловят TLE и RE (глубокая рекурсия), и не зависят от того, что модель вспомнила в общем списке гипотез."""
        try:
            data = await ctx.ask_json(prompts.max_tests(ctx.statement, ctx.code, ctx.language), ("tests",))
        except AgentError as e:
            await ctx.log(f"Тесты максимального размера не получены: {e}")
            return
        for i, t in enumerate([x for x in data["tests"] if isinstance(x, dict)][:4]):
            ctx.check_cancel()
            if ctx.out_of_time():
                break
            name = "Макс. тест: " + str(t.get("name") or i + 1)
            try:
                gen = await ctx.build("python", str(t["generator_code"]), f"max{i}")
                r = await ctx.run(gen, "", 30.0)
            except (sandbox.CompileError, KeyError):
                r = None
            if not r or r.status != "ok":
                ctx.attempts.append(Attempt(name, "hypothesis", "error", "генератор не отработал"))
                continue
            if await ctx.try_test(name, "hypothesis", r.stdout):
                await ctx.log(f"Контртест найден на тесте максимального размера: {name}")
                return

    async def _pass(self, ctx: Context) -> None:
        for i, h in enumerate(ctx.hypotheses):
            ctx.check_cancel()
            if ctx.out_of_time():
                break
            name = str(h.get("name") or f"Гипотеза {i + 1}")
            if h.get("kind") == "generator":
                try:
                    gen = await ctx.build("python", str(h["content"]), f"hyp{i}")
                    r = await ctx.run(gen, "", 10.0)
                except sandbox.CompileError:
                    r = None
                if not r or r.status != "ok" or not r.stdout:
                    if r is not None and r.status == "ok":
                        # Empty input can itself be legal for some tasks.
                        if await ctx.try_test(name, "hypothesis", r.stdout):
                            return
                    # Models sometimes mark a literal input as a Python generator.
                    # The normal validator + successful oracle must still accept it.
                    await ctx.log(f"{name}: генератор не отработал; проверяем содержимое как готовый вход")
                    if await ctx.try_test(name, "hypothesis", str(h["content"])):
                        await ctx.log(f"Контртест найден после исправления типа гипотезы: {name}")
                        return
                    continue
                inp = r.stdout
            else:
                inp = str(h["content"])
            if await ctx.try_test(name, "hypothesis", inp):
                await ctx.log(f"Контртест найден по гипотезе: {name}")
                return


class ExhaustiveTupleStep(Step):
    name = "Полный перебор малых целочисленных входов"

    async def run(self, ctx: Context) -> None:
        bounds = ctx.spec.get("exhaustive_bounds")
        if bounds is None:
            return
        if not isinstance(bounds, list) or not 1 <= len(bounds) <= 8:
            raise AgentError("exhaustive_bounds: ожидается от 1 до 8 диапазонов")
        ranges, total = [], 1
        for pair in bounds:
            if (not isinstance(pair, (list, tuple)) or len(pair) != 2
                    or any(type(v) is not int for v in pair) or pair[0] > pair[1]):
                raise AgentError("exhaustive_bounds: диапазоны должны быть [целое min, целое max]")
            total *= pair[1] - pair[0] + 1
            if total > 256:
                raise AgentError("Полный перебор ограничен 256 сочетаниями")
            ranges.append(range(pair[0], pair[1] + 1))
        await ctx.log(f"Полный перебор: {total} сочетаний; каждый вход проходит валидатор и эталон")
        for index, values in enumerate(itertools.product(*ranges), 1):
            ctx.check_cancel()
            if ctx.out_of_time():
                break
            inp = " ".join(map(str, values)) + "\n"
            if await ctx.try_test(f"Полный перебор #{index}/{total}", "exhaustive", inp):
                await ctx.log(f"Контртест найден полным перебором на сочетании {index}/{total}")
                return


class StressStep(Step):
    name = "Стресс-тестирование против эталона"

    async def run(self, ctx: Context) -> None:
        try:
            data = await ctx.ask_json(
                prompts.stress_generator(ctx.statement, str(ctx.spec.get("constraints", ""))),
                ("generator_code",))
            gen = await ctx.build("python", data["generator_code"], "stress_gen")
        except (AgentError, sandbox.CompileError) as e:
            await ctx.log(f"Стресс-генератор недоступен: {e}")
            return

        started, n, invalid, first_err = time.monotonic(), 0, 0, ""
        rej: list[str] = []                       # тесты стресс-генератора, которые отбраковал валидатор
        base, checkpoint = ctx.tests_run, 12
        while n < settings.stress_max_iters and time.monotonic() - started < settings.stress_seconds:
            ctx.check_cancel()
            if ctx.out_of_time():
                break
            if n >= checkpoint and ctx.tests_run == base:      # за 12 попыток ни одного допустимого теста
                fixed = await ctx.repair_validator()
                if not fixed and getattr(settings, "allow_unvalidated", False) and not ctx.unvalidated:
                    ctx.unvalidated = True
                    await ctx.log("Валидатор не удалось починить: продолжаем без него (низкая уверенность)")
                    fixed = True
                if fixed:
                    checkpoint = n + 12
                elif ctx.invalid_count == 0 and invalid:
                    await ctx.log(f"Генератор случайных тестов не работает (ошибка: {first_err}); стресс-тест прерван")
                    break
                else:
                    new_code = await ctx.repair_generator(str(data["generator_code"]), rej)
                    if new_code:
                        try:
                            gen = await ctx.build("python", new_code, "stress_gen_fixed")
                            data["generator_code"] = new_code
                            rej.clear()
                            base, checkpoint = ctx.tests_run, n + 12
                            await ctx.log("Генератор случайных тестов исправлен: он выдавал недопустимые тесты")
                            continue
                        except sandbox.CompileError:
                            pass
                    await ctx.log("Все случайные тесты отбракованы валидатором; стресс-тест прерван")
                    break
            n += 1
            r = await ctx.run(gen, "", 5.0, args=(n,))
            if r.status != "ok":
                invalid += 1
                if not first_err:
                    first_err = (r.stderr.strip().splitlines() or [r.status])[-1][:160]
                continue
            before = ctx.invalid_count
            hit = await ctx.try_test(f"Случайный тест #{n}", "stress", r.stdout, record=False)
            if ctx.invalid_count > before and len(rej) < 3 and len(r.stdout) <= 5000:
                rej.append(r.stdout)
            if hit:
                ctx.attempts.append(Attempt(f"Случайные малые тесты ({n} шт.)", "stress", ctx.found.verdict.lower()))
                await ctx.log(f"Расхождение найдено на случайном тесте #{n}")
                return
        ctx.attempts.append(Attempt(f"Случайные малые тесты ({n} шт.)", "stress", "no_diff"))
        if invalid:
            await ctx.log(f"Генератор выдал {invalid} невалидных тестов из {n}" + (f"; первая ошибка: {first_err}" if first_err else ""))


class VerifyStep(Step):
    name = "Верификация контртеста"
    runs_when_found = True

    async def run(self, ctx: Context) -> None:
        if not ctx.found:
            return
        f = ctx.found
        ev = await ctx.evaluate(f.input)          # повторный независимый прогон
        if ev.kind != f.verdict.lower():
            await ctx.log("Контртест не воспроизвёлся — отбрасываем")
            ctx.attempts.append(Attempt("Верификация", "verify", "error", "не воспроизвёлся"))
            ctx.found = None
            return
        f.unvalidated = f.unvalidated or ev.unvalidated
        ctx.verified = True
        try:
            data = await ctx.ask_json(
                prompts.explain(ctx.statement, ctx.code, f.verdict, f.input, f.expected, f.actual),
                ("explanation",))
            f.explanation = str(data["explanation"])
        except (AgentError, QuotaExceeded):
            f.explanation = {"WA": "Решение выдаёт ответ, отличный от эталонного.",
                             "RE": "Решение аварийно завершается на этом входе.",
                             "TLE": "Решение не укладывается в ограничение по времени."}[f.verdict]


def default_pipeline() -> list[Step]:
    return [ParseStep(), AnalyzeStep(), HypothesisStep(), ExhaustiveTupleStep(), StressStep(), VerifyStep()]


async def run_agent(ctx: Context, pipeline: list[Step] | None = None) -> dict:
    pipeline = pipeline or default_pipeline()
    for i, step in enumerate(pipeline):
        ctx.check_cancel()
        await ctx.emit("step", index=i, name=step.name)
        if ctx.found and not step.runs_when_found:
            continue
        await step.run(ctx)
    await ctx.emit("step", index=len(pipeline), name="done")
    return ctx.result()
