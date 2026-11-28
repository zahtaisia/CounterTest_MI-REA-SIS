"""Устойчивость агента: (1) рекурсивный эталон на глубоком тесте, (2) режим без валидатора, (3) отладочные данные.
   python3 tests/test_robustness.py"""
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from app import agent                              # noqa: E402
from app.config import settings                    # noqa: E402
from app.jobs import JobManager                    # noqa: E402
from app.mock_llm import MockLLM                   # noqa: E402
from polygon.tasks import TASKS                    # noqa: E402

TREE = next(t for t in TASKS if t["id"] == "tree_depth")

TREE_VALIDATOR = """import sys
t = list(map(int, sys.stdin.read().split()))
n = t[0]
if not (1 <= n <= 10**5) or len(t) != 1 + 2 * (n - 1):
    sys.exit(1)
"""
RECURSIVE_REFERENCE = """import sys
d = sys.stdin.read().split(); n = int(d[0])
adj = [[] for _ in range(n + 1)]
for i in range(n - 1):
    u = int(d[1 + 2 * i]); v = int(d[2 + 2 * i]); adj[u].append(v); adj[v].append(u)
def dfs(v, p):
    b = 0
    for w in adj[v]:
        if w != p:
            b = max(b, dfs(w, v) + 1)
    return b
print(dfs(1, 0))
"""
CHAIN_GEN = "n = 100000\nprint(n)\nfor i in range(1, n):\n    print(i, i + 1)\n"
SMALL_GEN = "import random, sys\nrandom.seed(int(sys.argv[1]))\nn = random.randint(1, 6)\nprint(n)\nfor i in range(2, n + 1):\n    print(random.randint(1, i - 1), i)\n"


class TreeLLM(MockLLM):
    """Рекурсивный эталон, как его часто пишет LLM."""
    async def complete(self, prompt, system=""):
        task = prompt.split("\n", 1)[0].strip()
        if task == "TASK=spec":
            return json.dumps({"time_limit_s": 1.0, "constraints": "tree", "checker": "tokens", "multiple_answers": False,
                               "validator_code": TREE_VALIDATOR, "reference_code": RECURSIVE_REFERENCE})
        if task == "TASK=hypotheses":
            return json.dumps({"hypotheses": [{"name": "Цепочка из 10^5 вершин", "rationale": "глубина", "kind": "generator",
                                               "content": CHAIN_GEN}]})
        if task == "TASK=stress":
            return json.dumps({"generator_code": SMALL_GEN})
        return await super().complete(prompt, system)


class BrokenValidatorLLM(MockLLM):
    async def complete(self, prompt, system=""):
        task = prompt.split("\n", 1)[0].strip()
        if task == "TASK=spec":
            d = json.loads(await super().complete(prompt, system))
            d["validator_code"] = "import sys\nsys.exit(1)\n"
            return json.dumps(d)
        if task == "TASK=fix_validator":
            return json.dumps({"verdict": "tests_were_wrong", "notes": "тесты неверны"})
        return await super().complete(prompt, system)


SUM_STATEMENT = "Дан массив из n чисел (1 ≤ n ≤ 10^5, |a_i| ≤ 10^9). Выведите сумму. Ограничение времени: 1 секунда."
SUM_CPP = ('#include <cstdio>\nint main(){int n;scanf("%d",&n);int s=0;'
           'for(int i=0;i<n;i++){int x;scanf("%d",&x);s+=x;}printf("%d\\n",s);}')

ok = True
def check(name, cond, extra=""):
    global ok
    ok &= bool(cond)
    print(f"[{'OK ' if cond else 'FAIL'}] {name} {extra}")


async def main():
    # 1) эталон без усиления падает на цепочке -> тест отбрасывается (старое поведение), с усилением — RE находится
    m = JobManager(TreeLLM())
    job = await m.wait(m.create("python", TREE["statement"], TREE["buggy"]))
    check("глубокий тест: рекурсивный эталон усилен, RE найден", job.status == "done" and job.result["verdict"] == "RE",
          f"(вердикт {job.result['verdict'] if job.result else job.error})")

    # 2) валидатор сломан и «подтверждён»: по умолчанию не ищем, при ALLOW_UNVALIDATED — находим с пометкой
    m = JobManager(BrokenValidatorLLM())
    job = await m.wait(m.create("cpp", SUM_STATEMENT, SUM_CPP))
    check("по умолчанию без валидатора контртест не выдаётся", job.result["verdict"] == "OK" and not job.result["unvalidated"])
    settings.allow_unvalidated = True
    job = await m.wait(m.create("cpp", SUM_STATEMENT, SUM_CPP))
    settings.allow_unvalidated = False
    check("ALLOW_UNVALIDATED: WA найден и помечен", job.result["verdict"] == "WA" and job.result["unvalidated"],
          f"(вердикт {job.result['verdict']}, unvalidated={job.result['unvalidated']})")

    # 3) отладочные данные доступны
    d = job.debug
    check("debug: код валидатора, отбракованные тесты и логи сохранены",
          "sys.exit(1)" in d["validator_code"] and d["rejected_samples"] and d["logs"])

    # 4) harden_python сохраняет поведение: код выхода и вывод
    from app import sandbox
    import tempfile
    wd = Path(tempfile.mkdtemp())
    good = sandbox.build("python", agent.harden_python("print(sum(map(int, input().split())))"), wd, "g", memory_mb=1024)
    r = good.run("1 2 3\n", 5)
    check("harden_python: вывод сохраняется", r.status == "ok" and r.stdout.strip() == "6")
    bad = sandbox.build("python", agent.harden_python("raise ValueError('x')"), wd, "b", memory_mb=1024)
    check("harden_python: исключение даёт ненулевой код", bad.run("", 5).status == "re")
    ex = sandbox.build("python", agent.harden_python("import sys\nsys.exit(3)"), wd, "e", memory_mb=1024)
    check("harden_python: sys.exit(3) даёт ненулевой код", ex.run("", 5).status == "re")

    print("ВСЁ ХОРОШО" if ok else "ЕСТЬ ОШИБКИ")
    sys.exit(0 if ok else 1)

asyncio.run(main())
