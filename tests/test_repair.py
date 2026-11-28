"""Самоисправление валидатора: LLM сначала пишет сломанный валидатор (отбраковывает всё), агент должен это заметить.
   python3 tests/test_repair.py"""
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.jobs import JobManager                    # noqa: E402
from app.mock_llm import MockLLM, _VALIDATOR      # noqa: E402

STATEMENT = "Дан массив из n чисел (1 ≤ n ≤ 10^5, |a_i| ≤ 10^9). Выведите сумму. Ограничение времени: 1 секунда."
CODE = ('#include <cstdio>\nint main(){int n;scanf("%d",&n);int s=0;'
        'for(int i=0;i<n;i++){int x;scanf("%d",&x);s+=x;}printf("%d\\n",s);}')


class BrokenValidatorLLM(MockLLM):
    def __init__(self, fix_verdict):
        self.fix_verdict = fix_verdict

    async def complete(self, prompt, system=""):
        task = prompt.split("\n", 1)[0].strip()
        if task == "TASK=spec":
            d = json.loads(await super().complete(prompt, system))
            d["validator_code"] = "import sys\nsys.exit(1)\n"          # отбраковывает всё
            return json.dumps(d)
        if task == "TASK=fix_validator":
            if self.fix_verdict == "validator_was_wrong":
                return json.dumps({"verdict": "validator_was_wrong", "notes": "x", "validator_code": _VALIDATOR})
            return json.dumps({"verdict": "tests_were_wrong", "notes": "тесты неверны"})
        return await super().complete(prompt, system)


async def run(llm):
    m = JobManager(llm)
    job = await m.wait(m.create("cpp", STATEMENT, CODE))
    logs = [e["text"] for e in job.events if e["type"] == "log"]
    return job, logs


async def main():
    ok = True
    job, logs = await run(BrokenValidatorLLM("validator_was_wrong"))
    good = job.status == "done" and job.result["verdict"] == "WA" and any("Валидатор исправлен" in l for l in logs)
    print(f"[{'OK ' if good else 'FAIL'}] сломанный валидатор -> агент исправил его и нашёл WA "
          f"(отбраковано до починки: {job.result['invalidTests'] if job.result else '-'})")
    ok &= good

    job, logs = await run(BrokenValidatorLLM("tests_were_wrong"))
    names = [a["name"] for a in job.result["attempts"]]
    good = (job.status == "done" and job.result["verdict"] == "OK" and any("подтверждён" in l for l in logs)
            and any("(12 шт.)" in n for n in names) and job.result["timeMs"] < 20000)
    print(f"[{'OK ' if good else 'FAIL'}] валидатор прав -> без ложных контртестов, стресс прерван рано ({job.result['timeMs']} мс)")
    ok &= good

    print("ВСЁ ХОРОШО" if ok else "ЕСТЬ ОШИБКИ")
    sys.exit(0 if ok else 1)

asyncio.run(main())
