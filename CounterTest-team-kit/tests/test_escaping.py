"""Двойное экранирование кода от LLM (как у GigaChat): литеральные \\n вместо переводов строк.
   python3 tests/test_escaping.py"""
import asyncio
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import agent                              # noqa: E402
from app.agent import fix_escaped_code             # noqa: E402
from app.jobs import JobManager                    # noqa: E402
from app.mock_llm import MockLLM                   # noqa: E402

ok = True
def check(name, cond, extra=""):
    global ok
    ok &= bool(cond)
    print(f"[{'OK ' if cond else 'FAIL'}] {name} {extra}")


def esc(code: str) -> str:
    """Имитация дефекта: переводы строк становятся двумя символами \\ и n."""
    return code.replace("\n", "\\n")


class DoubleEscapingLLM(MockLLM):
    async def complete(self, prompt, system=""):
        raw = await super().complete(prompt, system)
        task = prompt.split("\n", 1)[0].strip()
        d = json.loads(raw)
        if task == "TASK=spec":
            for k in ("validator_code", "reference_code"):
                d[k] = esc(d[k])
        elif task == "TASK=stress":
            d["generator_code"] = esc(d["generator_code"])
        elif task == "TASK=hypotheses":
            for h in d["hypotheses"]:
                if h["kind"] == "generator":
                    h["content"] = esc(h["content"])
        return json.dumps(d)


SUM_STATEMENT = "Дан массив из n чисел (1 ≤ n ≤ 10^5, |a_i| ≤ 10^9). Выведите сумму. Ограничение времени: 1 секунда."
SUM_CPP = ('#include <cstdio>\nint main(){int n;scanf("%d",&n);int s=0;'
           'for(int i=0;i<n;i++){int x;scanf("%d",&x);s+=x;}printf("%d\\n",s);}')


async def main():
    # --- функция исправления ---
    good = 'import sys\nprint("a\\n")\nx = "é"\n'
    check("исправный код не меняется", fix_escaped_code(good) == good)

    broken = esc('import sys\ndef f():\n    return 1\nprint(f())\n')
    fixed = fix_escaped_code(broken)
    check("двойное экранирование исправлено", fixed == 'import sys\ndef f():\n    return 1\nprint(f())\n')

    tricky = 'import sys\nd = sys.stdin.read().split("\\n")\nprint("привет")\n'      # \n внутри строкового литерала + кириллица
    check("\\n внутри строки и кириллица сохраняются", fix_escaped_code(esc(tricky)) == tricky or
          fix_escaped_code(tricky) == tricky)
    fenced = "```python\nprint(1)\n```"
    check("обёртка ```python``` снимается", fix_escaped_code(fenced).strip() == "print(1)")
    check("мусор остаётся как есть", fix_escaped_code("это не код (") == "это не код (")

    # --- сквозной сценарий ---
    # These two experiments deliberately change the repair implementation. Give them
    # independent preparation caches, so the control cannot reuse repaired code.
    cache1 = tempfile.TemporaryDirectory(prefix="escaping_fixed_")
    cache2 = tempfile.TemporaryDirectory(prefix="escaping_control_")
    m = JobManager(DoubleEscapingLLM(), storage_dir=Path(cache1.name))
    job = await m.wait(m.create("cpp", SUM_STATEMENT, SUM_CPP))
    logs = [e["text"] for e in job.events if e["type"] == "log"]
    check("двойное экранирование от LLM: агент всё равно находит WA",
          job.status == "done" and job.result["verdict"] == "WA",
          f"(вердикт {job.result['verdict'] if job.result else job.error})")
    check("в логе есть пометка об исправлении кода", any("исправлен" in l for l in logs))

    # --- контроль: без исправления сценарий проваливается (как у вас) ---
    original = agent.fix_escaped_code
    agent.fix_escaped_code = lambda c: c
    m2 = JobManager(DoubleEscapingLLM(), storage_dir=Path(cache2.name))
    job2 = await m2.wait(m2.create("cpp", SUM_STATEMENT, SUM_CPP))
    agent.fix_escaped_code = original
    await m.drain()
    await m2.drain()
    cache1.cleanup()
    cache2.cleanup()
    res = job2.result["verdict"] if job2.result else f"ошибка: {job2.error}"
    check("контроль: без исправления контртест НЕ находится", job2.status != "done" or job2.result["verdict"] == "OK",
          f"({res}; отбраковано {job2.result['invalidTests'] if job2.result else '-'})")

    print("ВСЁ ХОРОШО" if ok else "ЕСТЬ ОШИБКИ")
    sys.exit(0 if ok else 1)

asyncio.run(main())
