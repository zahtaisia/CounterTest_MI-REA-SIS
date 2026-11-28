"""Тесты максимального размера: модель в общем списке предлагает только маленькие деревья,
но отдельный запрос про максимальный размер находит RE на глубокой рекурсии.
   python3 tests/test_max_tests.py"""
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from app import prompts                            # noqa: E402
from app.jobs import JobManager                    # noqa: E402
from app.mock_llm import MockLLM                   # noqa: E402
from polygon.tasks import TASKS                    # noqa: E402

TREE = next(t for t in TASKS if t["id"] == "tree_depth")
VALIDATOR = """import sys
t = list(map(int, sys.stdin.read().split()))
n = t[0]
if not (1 <= n <= 10**5) or len(t) != 2 * n - 1:
    sys.exit(1)
"""
SMALL_GEN = ("import random, sys\nrandom.seed(int(sys.argv[1]))\nn = random.randint(1, 6)\nprint(n)\n"
             "for i in range(2, n + 1):\n    print(random.randint(1, i - 1), i)\n")
CHAIN = "n = 100000\nprint(n)\nfor i in range(1, n):\n    print(i, i + 1)\n"

ok = True
def check(name, cond, extra=""):
    global ok
    ok &= bool(cond)
    print(f"[{'OK ' if cond else 'FAIL'}] {name} {extra}")


class SmallOnlyLLM(MockLLM):
    seen = []
    async def complete(self, prompt, system=""):
        task = prompt.split("\n", 1)[0].strip()
        self.seen.append(task)
        if task == "TASK=spec":
            return json.dumps({"time_limit_s": 1.0, "constraints": "tree", "checker": "tokens", "multiple_answers": False,
                               "validator_code": VALIDATOR, "reference_code": TREE["correct"]})
        if task == "TASK=hypotheses":      # только маленькие деревья — как у модели в неудачных прогонах
            return json.dumps({"hypotheses": [
                {"name": "цепочка из 10", "rationale": "x", "kind": "generator",
                 "content": "print(10)\nfor i in range(1, 10):\n    print(i, i + 1)"}]})
        if task == "TASK=stress":
            return json.dumps({"generator_code": SMALL_GEN})
        if task == "TASK=max_tests":
            return json.dumps({"tests": [{"name": "цепочка 10^5", "generator_code": CHAIN}]})
        return await super().complete(prompt, system)


async def main():
    llm = SmallOnlyLLM()
    m = JobManager(llm)
    job = await m.wait(m.create("python", TREE["statement"], TREE["buggy"]))
    names = [a["name"] for a in job.result["attempts"]] if job.result else []
    check("маленькие гипотезы не находят RE, а тест максимального размера находит",
          job.status == "done" and job.result["verdict"] == "RE", f"(вердикт {job.result['verdict'] if job.result else job.error})")
    check("в попытках есть «Макс. тест»", any(n.startswith("Макс. тест") for n in names))

    p = prompts.hypotheses("условие", "код", "python", 8)
    check("в промпт гипотез добавлена подсказка про лимит рекурсии Python", "recursion limit is 1000" in p)
    check("в промпте максимальных тестов есть подсказка по языку", "recursion limit is 1000" in prompts.max_tests("у", "к", "python"))
    check("для C++ подсказка своя", "signed int overflow" in prompts.max_tests("у", "к", "cpp"))

    print("ВСЁ ХОРОШО" if ok else "ЕСТЬ ОШИБКИ")
    sys.exit(0 if ok else 1)

asyncio.run(main())
