#!/usr/bin/env python3
"""Отправка ZIP с контртестами через client.py, ожидание проверки и итоговый отчёт.

Положить рядом с client.py (корень CounterTest-team-kit). Токен берётся так же, как у client.py:
HACK_TOKEN или .secrets/participant.token. Ключ Qwen и токен в вывод не попадают.

Примеры:
  python3 submit_and_watch.py runs/tasks-6-qwen/submission.zip
  python3 submit_and_watch.py my_tests/            # папка с файлами N-M.in
  python3 submit_and_watch.py a.zip --dry-run      # только проверить, ничего не отправляя
  python3 submit_and_watch.py a.zip --include-hacked   # отправить и уже взломанные пары
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NAME_RE = re.compile(r"^[0-9]{1,16}-[0-9]{1,16}\.in$")
# Лимиты из ответа сервера (problems -> limits)
MAX_FILES, MAX_ZIP, MAX_UNCOMPRESSED, MIN_INTERVAL, MAX_PENDING = 128, 15 * 1024 * 1024, 20 * 1024 * 1024, 30, 3
STATE_FILE = ROOT / ".last_submit_time"


def run_client(client: Path, *args: str) -> tuple[int, dict]:
    """Вызывает client.py и разбирает его JSON-вывод (он печатает только JSON)."""
    p = subprocess.run([sys.executable, str(client), *args], capture_output=True, text=True)
    out = (p.stdout or "").strip()
    try:
        data = json.loads(out) if out else {}
    except ValueError:
        data = {"error": {"code": "BAD_OUTPUT", "message": (out or p.stderr)[:300]}}
    if p.returncode != 0 and not data and p.stderr:
        data = {"error": {"code": "CLIENT_ERROR", "message": p.stderr.strip()[-300:]}}
    return p.returncode, data


def is_hacked(value) -> bool:
    return value == "HACKED" or (isinstance(value, list) and "HACKED" in value)


def collect(source: Path) -> dict[str, bytes]:
    """Берёт тесты из ZIP или папки и проверяет формат: только N-M.in, в корне, без вложенных папок."""
    files: dict[str, bytes] = {}
    if source.is_dir():
        for path in sorted(source.glob("*.in")):
            files[path.name] = path.read_bytes()
    else:
        with zipfile.ZipFile(source) as z:
            for info in z.infolist():
                if info.is_dir() or "__MACOSX" in info.filename:
                    continue
                if "/" in info.filename or "\\" in info.filename:
                    raise SystemExit(f"В ZIP файл лежит во вложенной папке: {info.filename}. Нужно класть прямо в корень.")
                files[info.filename] = z.read(info)
    bad = [n for n in files if not NAME_RE.match(n)]
    if bad:
        raise SystemExit("Неверные имена (нужно вида 4-1.in): " + ", ".join(sorted(bad)[:5]))
    empty = [n for n, b in files.items() if not b.strip()]
    if empty:
        raise SystemExit("Пустые файлы: " + ", ".join(sorted(empty)[:5]))
    if not files:
        raise SystemExit("В источнике нет ни одного файла N-M.in")
    return files


def build_zip(files: dict[str, bytes]) -> bytes:
    """Стабильный ZIP: одинаковый набор файлов даёт тот же архив и тот же ключ повтора."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name in sorted(files, key=lambda s: tuple(map(int, s[:-3].split("-")))):
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, files[name])
    return buf.getvalue()


def find_id(obj):
    """Ищет id посылки в ответе submit (точные названия полей мне неизвестны)."""
    if isinstance(obj, dict):
        for key in ("submission_id", "id", "submission"):
            v = obj.get(key)
            if isinstance(v, str) and v:
                return v
        for v in obj.values():
            r = find_id(v)
            if r:
                return r
    return None


def wait_interval() -> None:
    try:
        last = float(STATE_FILE.read_text())
    except (OSError, ValueError):
        return
    left = MIN_INTERVAL + 1 - (time.time() - last)
    if left > 0:
        print(f"Пауза {left:.0f} с (между посылками должно пройти {MIN_INTERVAL} с)…", flush=True)
        time.sleep(left)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("source", type=Path, help="ZIP или папка с файлами N-M.in")
    ap.add_argument("--client", type=Path, default=ROOT / "client.py")
    ap.add_argument("--include-hacked", action="store_true", help="не пропускать уже взломанные пары")
    ap.add_argument("--dry-run", action="store_true", help="проверить и показать план, ничего не отправляя")
    ap.add_argument("--poll", type=float, default=8.0, help="период опроса, с")
    ap.add_argument("--timeout", type=float, default=900.0, help="сколько ждать проверку, с")
    args = ap.parse_args()

    files = collect(args.source)
    print(f"Найдено тестов: {len(files)} ({', '.join(sorted(files)[:8])}{'…' if len(files) > 8 else ''})")

    rc, before = run_client(args.client, "progress")
    if rc != 0 or "results" not in before:
        print("Не удалось получить progress:", json.dumps(before, ensure_ascii=False)[:300])
        print("Проверьте HACK_TOKEN / .secrets/participant.token и доступ к серверу.")
        return 1
    res_before = before["results"]

    if not args.include_hacked:
        skipped = sorted(n for n in files if is_hacked(res_before.get(n[:-3])))
        for n in skipped:
            del files[n]
        if skipped:
            print(f"Пропущено уже взломанных: {len(skipped)} ({', '.join(skipped[:8])}{'…' if len(skipped) > 8 else ''})")
    unknown = sorted(n for n in files if n[:-3] not in res_before)
    if unknown:
        print("Внимание: этих пар нет в списке сервера, возможно опечатка в номере:", ", ".join(unknown))
    if not files:
        print("Отправлять нечего: все эти пары уже взломаны.")
        return 0

    data = build_zip(files)
    total = sum(len(b) for b in files.values())
    if len(files) > MAX_FILES or len(data) > MAX_ZIP or total > MAX_UNCOMPRESSED:
        print(f"Превышены лимиты архива: файлов {len(files)}/{MAX_FILES}, ZIP {len(data)}/{MAX_ZIP}, распакованно {total}/{MAX_UNCOMPRESSED}")
        return 1
    key = "ct-" + hashlib.sha256(data).hexdigest()[:32]
    print(f"К отправке: {len(files)} файл(ов), ZIP {len(data) / 1024:.0f} КиБ, ключ повтора {key}")
    if args.dry_run:
        print("--dry-run: ничего не отправлено.")
        return 0

    pending = before.get("pending_submissions") or []
    while len(pending) >= MAX_PENDING:
        print(f"В очереди уже {len(pending)} посылки (максимум {MAX_PENDING}), жду…", flush=True)
        time.sleep(args.poll)
        _, cur = run_client(args.client, "progress")
        pending = cur.get("pending_submissions") or []

    wait_interval()
    with tempfile.TemporaryDirectory() as tmp:
        zpath = Path(tmp) / "submission.zip"
        zpath.write_bytes(data)
        rc, sub = run_client(args.client, "submit", str(zpath), "--key", key)
    STATE_FILE.write_text(str(time.time()))
    print("Ответ сервера на отправку:", json.dumps(sub, ensure_ascii=False)[:400])
    if rc != 0 or "error" in sub:
        print("Отправка не удалась. Если это обрыв связи, повторите ту же команду: ключ повтора совпадёт и дубля не будет.")
        return 1
    sid = find_id(sub)

    t0, last_status = time.time(), None
    after = before
    while time.time() - t0 < args.timeout:
        time.sleep(args.poll)
        _, cur = run_client(args.client, "progress")
        if "results" in cur:
            after = cur
        if sid:
            _, st = run_client(args.client, "status", sid)
            line = json.dumps(st, ensure_ascii=False)[:300]
            if line != last_status:
                print("status:", line, flush=True)
                last_status = line
        if "results" in cur and not (cur.get("pending_submissions") or []):
            break
    else:
        print("Время ожидания вышло, проверка ещё идёт. Позже: python3 client.py progress")

    res_after = after.get("results", {})
    mine = {n[:-3] for n in files}
    gained = sorted(p for p in mine if is_hacked(res_after.get(p)) and not is_hacked(res_before.get(p)))
    failed = sorted(p for p in mine if not is_hacked(res_after.get(p)))
    lost = sorted(p for p, v in res_before.items() if is_hacked(v) and not is_hacked(res_after.get(p)))
    n_after = sum(is_hacked(v) for v in res_after.values())
    n_before = sum(is_hacked(v) for v in res_before.values())
    print("\n=== ИТОГ ===")
    print(f"Взломано всего: {n_before} → {n_after} из {len(res_after) or len(res_before)}")
    print("Новые взломы:", ", ".join(gained) or "нет")
    print("Не засчитаны:", ", ".join(failed) or "нет")
    if lost:
        print("!!! СЧЁТ УПАЛ у пар:", ", ".join(lost), "— сразу напишите организаторам.")
    return 0 if not lost else 2


if __name__ == "__main__":
    sys.exit(main())
