"""Генератор случайных тестов выдаёт недопустимые тесты, валидатор прав: агент чинит ГЕНЕРАТОР.
   Плюс: починка валидатора получает факты о тесте, а повторная попытка — просьбу пересчитать условие.
   python3 tests/test_generator_repair.py"""
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import prompts                            # noqa: E402
from app.jobs import JobManager                    # noqa: E402
from app.mock_llm import MockLLM, _STRESS          # noqa: E402

STATEMENT = "Дан массив из n чисел (1 ≤ n ≤ 10^5, |a_i| ≤ 10^9). Выведите сумму. Ограничение времени: 1 секунда."
CPP = ('#include <cstdio>\nint main(){int n;scanf("%d",&n);int s=0;'
       'for(int i=0;i<n;i++){int x;scanf("%d",&x);s+=x;}printf("%d\\n",s);}')

ok = True
def check(name, cond, extra=""):
    global ok
    ok &= bool(cond)
    print(f"[{'OK ' if cond else 'FAIL'}] {name} {extra}")


class BadGeneratorLLM(MockLLM):
    """Единственный путь к находке — исправленный стресс-генератор."""
    def __init__(self, fix_works=True):
        self.fix_works = fix_works
        self.gen_prompts = []

    async def complete(self, prompt, system=""):
        task = prompt.split("\n", 1)[0].strip()
        if task == "TASK=hypotheses":
            return json.dumps({"hypotheses": [{"name": "малый", "rationale": "x", "kind": "input", "content": "1\n5\n"}]})
        if task == "TASK=max_tests":
            return json.dumps({"tests": []})
        if task == "TASK=stress":
            return json.dumps({"generator_code": "print(0)"})           # n = 0 нарушает 1 <= n
        if task == "TASK=fix_validator":
            return json.dumps({"verdict": "tests_were_wrong", "notes": "валидатор верен"})
        if task == "TASK=fix_generator":
            self.gen_prompts.append(prompt)
            return json.dumps({"generator_code": _STRESS if self.fix_works else "print(0)"})
        return await super().complete(prompt, system)


async def main():
    llm = BadGeneratorLLM(True)
    m = JobManager(llm)
    job = await m.wait(m.create("cpp", STATEMENT, CPP))
    logs = [e["text"] for e in job.events if e["type"] == "log"]
    check("недопустимый генератор исправлен, WA найден на случайных тестах",
          job.status == "done" and job.result["verdict"] == "WA", f"(вердикт {job.result['verdict'] if job.result else job.error})")
    check("в логе: генератор исправлен", any("Генератор случайных тестов исправлен" in l for l in logs))
    check("в промпт починки попала трассировка отказа валидатора",
          llm.gen_prompts and "last executed lines" in llm.gen_prompts[0] and "0 < 1" not in llm.gen_prompts[0]
          and "10**5" in llm.gen_prompts[0])

    llm2 = BadGeneratorLLM(False)
    m2 = JobManager(llm2)
    job2 = await m2.wait(m2.create("cpp", STATEMENT, CPP))
    logs2 = [e["text"] for e in job2.events if e["type"] == "log"]
    check("генератор остался плохим: честный пропуск, без ложного контртеста, без зацикливания",
          job2.status == "done" and job2.result["verdict"] == "OK" and any("стресс-тест прерван" in l for l in logs2))

    ev = [{"test": "3\n0 1\n2 3\n4 5", "trace": "3: if len(d) != 2 + 2 * int(d[0]):", "reference": "принял тест и вывел: '3'",
           "stats": "7 whitespace-separated tokens, 4 lines, first token '3'"}]
    p1 = prompts.fix_validator("условие", "код", ev, attempt=1)
    p2 = prompts.fix_validator("условие", "код", ev, attempt=2)
    check("в промпте починки валидатора есть факты о тесте", "7 whitespace-separated tokens" in p1)
    check("повторная попытка просит пересчитать условие", "Recheck by explicit calculation" in p2 and "Recheck" not in p1)

    print("ВСЁ ХОРОШО" if ok else "ЕСТЬ ОШИБКИ")
    sys.exit(0 if ok else 1)

asyncio.run(main())
