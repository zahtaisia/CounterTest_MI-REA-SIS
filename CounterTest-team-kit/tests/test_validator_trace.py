"""Валидатор с логической ошибкой (как в segments_union) и рекурсивный валидатор (как в tree_depth).
   python3 tests/test_validator_trace.py"""
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from app import agent                              # noqa: E402
from app.jobs import JobManager                    # noqa: E402
from app.mock_llm import MockLLM                   # noqa: E402
from polygon.tasks import TASKS                    # noqa: E402

SEG = next(t for t in TASKS if t["id"] == "segments_union")
TREE = next(t for t in TASKS if t["id"] == "tree_depth")

# как у GigaChat: 2 + 2*n вместо 1 + 2*n
OFF_BY_ONE = """import sys
def validate():
    data = sys.stdin.read().split()
    if len(data) != 2 + 2 * int(data[0]):
        return False
    n = int(data[0])
    if not (1 <= n <= 10**5):
        return False
    for i in range(n):
        l, r = int(data[1 + 2 * i]), int(data[2 + 2 * i])
        if not (0 <= l <= r <= 10**9):
            return False
    return True
if not validate():
    exit(1)
"""
GOOD_SEG_VALIDATOR = OFF_BY_ONE.replace("2 + 2 * int", "1 + 2 * int")

RECURSIVE_VALIDATOR = """import sys
def main():
    t = list(map(int, sys.stdin.read().split()))
    n = t[0]
    if not (1 <= n <= 10**5) or len(t) != 2 * n - 1:
        exit(1)
    adj = [[] for _ in range(n + 1)]
    for i in range(n - 1):
        u, v = t[1 + 2 * i], t[2 + 2 * i]
        if not (1 <= u <= n and 1 <= v <= n):
            exit(1)
        adj[u].append(v); adj[v].append(u)
    seen = [False] * (n + 1)
    def dfs(v):
        seen[v] = True
        for w in adj[v]:
            if not seen[w]:
                dfs(w)
    dfs(1)
    if not all(seen[1:]):
        exit(1)
main()
"""
CHAIN = "n = 100000\nprint(n)\nfor i in range(1, n):\n    print(i, i + 1)\n"
SMALL_SEG = ("import random, sys\nrandom.seed(int(sys.argv[1]))\nn = random.randint(1, 4)\nprint(n)\n"
             "for _ in range(n):\n    l = random.randint(0, 6); print(l, l + random.randint(0, 3))\n")

ok = True
def check(name, cond, extra=""):
    global ok
    ok &= bool(cond)
    print(f"[{'OK ' if cond else 'FAIL'}] {name} {extra}")


class SegLLM(MockLLM):
    """Валидатор чинится ТОЛЬКО если в промпте есть строка отказа и показание эталона (то, что мы добавили)."""
    prompts_seen = []

    async def complete(self, prompt, system=""):
        task = prompt.split("\n", 1)[0].strip()
        if task == "TASK=spec":
            return json.dumps({"time_limit_s": 1.0, "constraints": "segments", "checker": "tokens",
                               "multiple_answers": False, "validator_code": OFF_BY_ONE,
                               "reference_code": SEG["correct"]})
        if task == "TASK=hypotheses":
            return json.dumps({"hypotheses": [
                {"name": "без перекрытий", "rationale": "x", "kind": "input", "content": "3\n0 1\n2 3\n4 5\n"},
                {"name": "касание концов", "rationale": "x", "kind": "input", "content": "2\n1 2\n2 3\n"}]})
        if task == "TASK=stress":
            return json.dumps({"generator_code": SMALL_SEG})
        if task == "TASK=fix_validator":
            self.prompts_seen.append(prompt)
            saw_line = "len(data) != 2 + 2 * int(data[0])" in prompt
            saw_ref = "принял тест и вывел" in prompt
            if saw_line and saw_ref:
                return json.dumps({"verdict": "validator_was_wrong", "notes": "токенов должно быть 1 + 2n",
                                   "validator_code": GOOD_SEG_VALIDATOR})
            return json.dumps({"verdict": "tests_were_wrong", "notes": "не вижу ошибки"})
        return await super().complete(prompt, system)


class TreeLLM(MockLLM):
    async def complete(self, prompt, system=""):
        task = prompt.split("\n", 1)[0].strip()
        if task == "TASK=spec":
            return json.dumps({"time_limit_s": 1.0, "constraints": "tree", "checker": "tokens", "multiple_answers": False,
                               "validator_code": RECURSIVE_VALIDATOR, "reference_code": TREE["correct"]})
        if task == "TASK=hypotheses":
            return json.dumps({"hypotheses": [{"name": "цепочка", "rationale": "x", "kind": "generator", "content": CHAIN}]})
        if task == "TASK=stress":
            return json.dumps({"generator_code": "print(1)"})
        return await super().complete(prompt, system)


class BrokenGeneratorLLM(MockLLM):
    async def complete(self, prompt, system=""):
        task = prompt.split("\n", 1)[0].strip()
        if task == "TASK=hypotheses":
            return json.dumps({"hypotheses": []})
        if task == "TASK=max_tests":
            return json.dumps({"tests": []})
        if task == "TASK=stress":
            return json.dumps({"generator_code": "raise ValueError('boom-generator')"})
        return await super().complete(prompt, system)


async def main():
    # 1) валидатор с off-by-one: трассировка + эталон позволяют его починить, WA находится
    llm = SegLLM()
    m = JobManager(llm)
    job = await m.wait(m.create("python", SEG["statement"], SEG["buggy"]))
    logs = [e["text"] for e in job.events if e["type"] == "log"]
    check("валидатор с off-by-one починен по трассировке, WA найден",
          job.status == "done" and job.result["verdict"] == "WA" and not job.result["unvalidated"],
          f"(вердикт {job.result['verdict'] if job.result else job.error})")
    check("в промпт попали строка отказа валидатора и показание эталона",
          llm.prompts_seen and "len(data) != 2 + 2 * int(data[0])" in llm.prompts_seen[0]
          and "принял тест и вывел" in llm.prompts_seen[0])
    check("в логе: валидатор исправлен", any("Валидатор исправлен" in l for l in logs))

    # 2) рекурсивный валидатор: на цепочке из 10^5 вершин больше не падает -> RE находится
    m = JobManager(TreeLLM())
    job = await m.wait(m.create("python", TREE["statement"], TREE["buggy"]))
    check("рекурсивный валидатор не падает на цепочке 10^5: RE найден",
          job.status == "done" and job.result["verdict"] == "RE",
          f"(вердикт {job.result['verdict'] if job.result else job.error}, отбраковано {job.result['invalidTests'] if job.result else '-'})")

    # 3) сломанный генератор: причина видна в логе
    m = JobManager(BrokenGeneratorLLM())
    job = await m.wait(m.create("python", SEG["statement"], SEG["buggy"]))
    logs = [e["text"] for e in job.events if e["type"] == "log"]
    check("сломанный генератор: в логе видна его ошибка", any("boom-generator" in l for l in logs), f"({[l for l in logs if 'енератор' in l][:1]})")

    # 4) учёт времени LLM
    check("в результате есть время работы LLM", job.result is not None and "llmSeconds" in job.result)

    print("ВСЁ ХОРОШО" if ok else "ЕСТЬ ОШИБКИ")
    sys.exit(0 if ok else 1)

asyncio.run(main())
