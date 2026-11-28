"""Прогон агента по полигону и сводная таблица.

  python3 tests/benchmark.py                       # все 10 задач, по одному разу
  python3 tests/benchmark.py --only sum_overflow,coin_greedy
  python3 tests/benchmark.py --runs 3              # по 3 прогона на задачу (LLM недетерминирована)

Каждый найденный контртест проверяется НЕЗАВИСИМО (свой валидатор + верное решение), поэтому видно ложные срабатывания.
Результаты пишутся в tests/polygon/results/*.json — можно сравнивать запуски (модели, промпты).
"""
import argparse
import asyncio
import contextlib
import io
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from app.config import settings      # noqa: E402
from app.jobs import JobManager      # noqa: E402
from app.llm import make_llm         # noqa: E402
from polygon.judge import Judge      # noqa: E402
from polygon.tasks import TASKS      # noqa: E402

ICON = {"FOUND": "✅", "OK": "✅", "MISSED": "➖", "ERROR": "⚠️ ", "FALSE_INVALID": "❌", "FALSE_NOT_REPRODUCED": "❌",
        "FALSE_POSITIVE": "❌"}
HINT = {"FOUND": "контртест найден и подтверждён", "OK": "ложных срабатываний нет",
        "MISSED": "контртест не найден", "ERROR": "ошибка выполнения",
        "FALSE_INVALID": "тест нарушает ограничения", "FALSE_NOT_REPRODUCED": "тест не ломает решение",
        "FALSE_POSITIVE": "нашёл ошибку в верном решении"}


async def run_one(mgr: JobManager, judge: Judge, task: dict) -> dict:
    control = task["witness"] is None
    row = {"id": task["id"], "title": task["title"], "lang": task["lang"], "control": control,
           "bug": task["bug"], "claimed": "", "independent": "", "tests": 0, "note": ""}
    t0 = time.time()
    with contextlib.redirect_stdout(io.StringIO()):          # прячем отладочные print из песочницы
        job = await mgr.wait(mgr.create(task["lang"], task["statement"], task["buggy"]))
    row["seconds"] = round(time.time() - t0, 1)
    row["debug"] = job.debug

    if job.status != "done":
        row.update(outcome="ERROR", note=(job.error or job.status).splitlines()[0][:160])
        return row
    r = job.result
    row.update(claimed=r["verdict"], tests=r["tests"], attempts=[a["name"] + ": " + a["status"] for a in r["attempts"]])
    row["invalid"] = r.get("invalidTests", 0)
    row["unvalidated"] = bool(r.get("unvalidated"))
    if not r["found"]:
        row["outcome"] = "OK" if control else "MISSED"
        if not control and r["tests"] == 0:
            row["note"] = (f"ни один тест не прошёл валидатор (отбраковано {row['invalid']})" if row["invalid"]
                           else "не было ни одного теста (гипотезы/генератор недоступны)")
        return row
    if control:
        row.update(outcome="FALSE_POSITIVE", note="контртест на верное решение", test=job.test_input[:300])
        return row
    inp = job.test_input
    row["test"] = inp[:300]
    if not task["validate"](inp):
        row.update(outcome="FALSE_INVALID", note="тест вне ограничений условия")
        return row
    with contextlib.redirect_stdout(io.StringIO()):
        v = await asyncio.to_thread(judge.verdict, inp)
    row["independent"] = v
    if v in ("OK", "ERROR"):
        row.update(outcome="FALSE_NOT_REPRODUCED", note=f"независимая проверка: {v}")
    else:
        row["outcome"] = "FOUND"
        if v != r["verdict"]:
            row["note"] = f"агент назвал {r['verdict']}, судья — {v}"
        if row["unvalidated"]:
            row["note"] = (row["note"] + " " if row["note"] else "") + "(без валидатора)"
    return row


async def main(args) -> int:
    if args.unvalidated:
        settings.allow_unvalidated = True
    tasks = [t for t in TASKS if not args.only or t["id"] in args.only.split(",")]
    if not tasks:
        sys.exit("Нет таких задач. Доступные: " + ", ".join(t["id"] for t in TASKS))
    llm = make_llm()
    mgr = JobManager(llm)
    print(f"Провайдер: {settings.llm_provider}, модель: {settings.llm_model or '(по умолчанию)'}; "
          f"задач: {len(tasks)}, прогонов на задачу: {args.runs}"
          f"{', режим без валидатора разрешён' if settings.allow_unvalidated else ''}\n")

    rows, t_all = [], time.time()
    for t in tasks:
        judge = await asyncio.to_thread(Judge, t)
        for run in range(args.runs):
            row = await run_one(mgr, judge, t)
            row["run"] = run + 1
            rows.append(row)
            tag = f" #{run + 1}" if args.runs > 1 else ""
            print(f"{ICON[row['outcome']]} {t['id']:15}{tag:4} {row['outcome']:21} "
                  f"агент={row['claimed'] or '-':4} судья={row['independent'] or '-':4} "
                  f"тестов={row['tests']:<4} {row['seconds']:>5} с  {row['note']}", flush=True)

    bug_rows = [r for r in rows if not r["control"]]
    ctl_rows = [r for r in rows if r["control"]]
    found = sum(r["outcome"] == "FOUND" for r in bug_rows)
    missed = sum(r["outcome"] == "MISSED" for r in bug_rows)
    errors = sum(r["outcome"] == "ERROR" for r in rows)
    false_pos = sum(r["outcome"].startswith("FALSE") for r in rows)
    print("\n" + "=" * 70)
    print(f"Найдено контртестов:    {found}/{len(bug_rows)}  ({100 * found // max(len(bug_rows), 1)}%)")
    print(f"Пропущено:              {missed}")
    unval = sum(r.get("unvalidated", False) and r["outcome"] == "FOUND" for r in rows)
    if settings.allow_unvalidated:
        print(f"  из найденных — без валидатора: {unval}")
    print(f"Ложных срабатываний:    {false_pos}  (недопустимый тест / не ломает решение / тест на верное решение)")
    print(f"Ошибок выполнения:      {errors}")
    if ctl_rows:
        print(f"Контрольная (без ошибки): {'пройдена' if all(r['outcome'] == 'OK' for r in ctl_rows) else 'ПРОВАЛЕНА'}")
    print(f"Общее время: {int(time.time() - t_all)} с")

    out = ROOT / "tests" / "polygon" / "results"
    out.mkdir(exist_ok=True)
    name = time.strftime("%Y%m%d_%H%M%S") + f"_{settings.llm_provider}_{(settings.llm_model or 'default').replace('/', '-')}.json"
    (out / name).write_text(json.dumps({"provider": settings.llm_provider, "model": settings.llm_model, "rows": rows},
                                       ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"Подробности: tests/polygon/results/{name}")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="", help="id задач через запятую")
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--unvalidated", action="store_true",
                    help="если валидатор не удалось починить — продолжать без него (низкая уверенность)")
    sys.exit(asyncio.run(main(ap.parse_args())))
