"""Показывает причины пропусков из последнего файла результатов: код валидатора, отбракованные тесты, логи.
   python3 tests/show_failures.py            # последний запуск
   python3 tests/show_failures.py --all      # включая успешные"""
import glob
import json
import sys
from pathlib import Path

root = Path(__file__).resolve().parent
files = sorted(glob.glob(str(root / "polygon" / "results" / "*.json")))
if not files:
    sys.exit("Нет файлов результатов: сначала запустите tests/benchmark.py")
data = json.load(open(files[-1], encoding="utf-8"))
print("Файл:", Path(files[-1]).name, "\n")
for r in data["rows"]:
    if r["outcome"] in ("FOUND", "OK") and "--all" not in sys.argv:
        continue
    d = r.get("debug") or {}
    print("=" * 70)
    print(f"{r['id']} #{r.get('run')}: {r['outcome']} {r.get('note', '')}")
    print("Ограничения (по версии LLM):", d.get("constraints"), "| лимит:", d.get("time_limit_s"))
    print("--- логи ---")
    for l in d.get("logs", []):
        print("  ", l)
    print("--- отбракованные тесты ---")
    for t in d.get("rejected_samples", []):
        print("  ", repr(t[:150]))
    print("--- валидатор ---")
    print(d.get("validator_code", "")[:1500])
    print("--- попытки ---")
    for a in r.get("attempts", []):
        print("  ", a)
