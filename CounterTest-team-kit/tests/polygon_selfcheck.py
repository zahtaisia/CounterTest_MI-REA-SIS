"""Проверка самого полигона (без LLM): ошибки в решениях настоящие, контртесты-свидетели рабочие.
   python3 tests/polygon_selfcheck.py"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from polygon.judge import Judge      # noqa: E402
from polygon.tasks import TASKS      # noqa: E402

EXPECT = {"sum_overflow": "WA", "max_subarray": "WA", "coin_greedy": "WA", "lower_bound": "WA", "pairs_sum": "TLE",
          "tree_depth": "RE", "lcm_overflow": "WA", "nonneg_mod": "WA", "segments_union": "WA"}

bad = 0
for t in TASKS:
    problems = []
    try:
        j = Judge(t)
    except Exception as e:
        print(f"[FAIL] {t['id']:15} не собралось: {str(e)[:200]}")
        bad += 1
        continue
    for s in t["samples"]:
        if not t["validate"](s):
            problems.append("sample не проходит валидатор")
        elif j.verdict(s) != "OK":
            problems.append(f"на sample решение уже неверно ({j.verdict(s)})")
    w = j.witness_text()
    if w is None:
        kind = "контрольная"
    else:
        if not t["validate"](w):
            problems.append("свидетель не проходит валидатор")
        got = j.verdict(w)
        kind = f"свидетель -> {got}"
        if got != EXPECT[t["id"]]:
            problems.append(f"ждали {EXPECT[t['id']]}, получили {got}")
    flag = "OK  " if not problems else "FAIL"
    bad += bool(problems)
    print(f"[{flag}] {t['id']:15} {t['lang']:6} {kind:20} {'; '.join(problems)}")
print("\nПолигон корректен" if not bad else f"\nПроблем: {bad}")
sys.exit(1 if bad else 0)
