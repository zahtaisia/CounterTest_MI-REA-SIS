"""Проверка ядра без FastAPI:  python tests/smoke_core.py
Гоняет агента (mock-LLM) на нескольких заведомо неверных решениях задачи «сумма массива»."""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.jobs import JobManager          # noqa: E402
from app.mock_llm import MockLLM         # noqa: E402

STATEMENT = ("Дан массив из n целых чисел (1 ≤ n ≤ 10^5, |a_i| ≤ 10^9). "
             "Выведите сумму всех элементов. Ограничение времени: 1 секунда.")

CPP_OVERFLOW = """#include <iostream>
using namespace std;
int main(){int n;cin>>n;int s=0;for(int i=0;i<n;i++){int x;cin>>x;s+=x;}cout<<s<<endl;}"""

PY_SKIP_LAST = """n = int(input())
a = list(map(int, input().split()))
print(sum(a[:-1]))"""

PY_CORRECT = """import sys
d = sys.stdin.read().split()
print(sum(map(int, d[1:int(d[0]) + 1])))"""

PY_SLOW = """import sys
d = sys.stdin.read().split()
a = list(map(int, d[1:]))
s = 0
for i in range(len(a)):
    for j in range(len(a)):
        if i == j:
            s += a[i]
print(s)"""

PY_CRASH = """n = int(input())
a = list(map(int, input().split()))
print(a[5] + sum(a))"""

CASES = [("cpp", CPP_OVERFLOW, "WA"), ("python", PY_SKIP_LAST, "WA"), ("python", PY_CORRECT, "OK"),
         ("python", PY_SLOW, "TLE"), ("python", PY_CRASH, "RE"), ("cpp", "int main( {", "ERROR")]


async def main():
    mgr = JobManager(MockLLM())
    ok = True
    for lang, code, want in CASES:
        job = await mgr.wait(mgr.create(lang, STATEMENT, code))
        if job.status == "error":
            got = "ERROR"
        else:
            got = job.result["verdict"]
        flag = "OK " if got == want else "FAIL"
        ok &= got == want
        steps = [e["index"] for e in job.events if e["type"] == "step"]
        print(f"[{flag}] {lang:6} ожидали {want:5} получили {got:5} шаги={steps}")
        if job.result and job.result["found"]:
            r = job.result
            print(f"       вход={r['input'][:40]!r} ожид={r['expected'][:20]!r} факт={r['actual'][:30]!r} "
                  f"тестов={r['tests']} {r['timeMs']} мс")
        if job.error:
            print("       ошибка:", job.error.splitlines()[0])
    print("ВСЁ ХОРОШО" if ok else "ЕСТЬ ОШИБКИ")
    sys.exit(0 if ok else 1)


asyncio.run(main())
