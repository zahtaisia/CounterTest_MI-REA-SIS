"""Team launcher: choose assigned tasks, generate tests, save ZIP for manual upload."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parent


def task_ids(value: str) -> set[str]:
    result = set()
    for part in value.split(","):
        if re.fullmatch(r"[0-9]+", part):
            result.add(str(int(part)))
        elif re.fullmatch(r"[0-9]+-[0-9]+", part):
            first, last = map(int, part.split("-"))
            if first > last or last - first > 1000:
                raise ValueError("Invalid task range")
            result.update(str(i) for i in range(first, last + 1))
        else:
            raise ValueError("Use task IDs such as 6, 6,7 or 6-10")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tasks", help="Assigned task IDs, e.g. 6, 6,7 or 6-10")
    parser.add_argument("--only", help="Exact pairs, e.g. 6-1,6-3")
    parser.add_argument("--mode", choices=("qwen", "samples", "exhaustive", "file-manager", "profiles"), default="qwen")
    parser.add_argument("--dataset", type=Path, default=ROOT / "datasets/problems.zip")
    parser.add_argument("--config", type=Path, default=ROOT / "configs/hse-2026.json")
    parser.add_argument("--env-file", type=Path, default=ROOT / ".env")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--seconds", type=float, default=180)
    parser.add_argument("--retry-errors", action="store_true")
    parser.add_argument("--rerun-not-found", action="store_true")
    args = parser.parse_args()
    if not args.tasks and not args.only:
        parser.error("Choose --tasks or --only to avoid re-running all 50 pairs")
    try:
        from dotenv import dotenv_values
    except ImportError:
        parser.error("Install dependencies: python -m pip install -r requirements.txt")
    env = os.environ.copy()
    if args.env_file.exists():
        for key, value in dotenv_values(args.env_file).items():
            if value is not None:
                env[key] = value
    env["LLM_PROVIDER"] = "qwen"
    env.setdefault("MAX_CONCURRENT_JOBS", "1")
    if not env.get("CXX") and sys.platform == "darwin":
        candidates = []
        for folder in (Path("/opt/homebrew/bin"), Path("/usr/local/bin")):
            candidates.extend(p for p in folder.glob("g++-*") if re.fullmatch(r"g\+\+-[0-9]+", p.name))
        if candidates:
            env["CXX"] = str(max(candidates, key=lambda p: int(p.name.split("-")[-1])))
    if args.mode == "qwen" and not env.get("TEAM_API_KEY", "").strip():
        parser.error("Set TEAM_API_KEY in .env or use a mode without the model")
    from app.dataset import load_dataset
    try:
        dataset = load_dataset(args.dataset)
        known = {f"{task.id}-{solution.id}": task.id for task in dataset for solution in task.solutions}
        selected_tasks = task_ids(args.tasks) if args.tasks else None
        if selected_tasks and selected_tasks - {task.id for task in dataset}:
            raise ValueError("Unknown task ID")
        selected = set(args.only.split(",")) if args.only else {pair for pair, task in known.items() if task in selected_tasks}
        if not selected or selected - set(known):
            raise ValueError("Unknown or empty solution selection")
        if selected_tasks and any(known[pair] not in selected_tasks for pair in selected):
            raise ValueError("--only contains a pair outside --tasks")
    except (OSError, ValueError) as error:
        parser.error(str(error))
    tasks = sorted({known[pair] for pair in selected}, key=int)
    output = args.output.resolve() if args.output else ROOT / "runs" / ("tasks-" + "-".join(tasks) + "-" + args.mode)
    pairs = ",".join(sorted(selected, key=lambda pair: tuple(map(int, pair.split("-")))))
    if args.mode == "profiles":
        if not set(tasks) <= {"6", "7", "8", "9", "10"}:
            parser.error("Offline contest profiles are available for the supplied tasks 6-10")
        command = [sys.executable, str(ROOT / "scripts/stress_contest_profiles.py"), str(args.dataset.resolve()),
                   "--config", str(args.config.resolve()), "--tasks", ",".join(tasks), "--only", pairs,
                   "--output", str(output), "--seconds", str(args.seconds)]
    elif args.mode == "file-manager":
        if len(tasks) != 1:
            parser.error("The File Manager profile accepts one task at a time")
        config = json.loads(args.config.read_text(encoding="utf-8"))
        metadata = config.get("tasks", {}).get(tasks[0], {})
        if metadata.get("checker") != "file_manager":
            parser.error("Selected task is not configured for the File Manager checker")
        timeout = metadata.get("tle_threshold_s", metadata.get("time_limit_s", 0.5))
        command = [sys.executable, str(ROOT / "scripts/stress_file_manager.py"), str(args.dataset.resolve()),
                   "--task", tasks[0], "--only", pairs, "--output", str(output),
                   "--seconds", str(args.seconds), "--timeout", str(timeout)]
    else:
        command = [sys.executable, str(ROOT / "scripts/run_contest.py"), str(args.dataset.resolve()),
                   "--config", str(args.config.resolve()), "--mode", args.mode,
                   "--only", pairs, "--output", str(output)]
        if args.retry_errors:
            command.append("--retry-errors")
        if args.rerun_not_found:
            command.append("--rerun-not-found")
    print(f"Tasks: {', '.join(tasks)}; solutions: {len(selected)}; mode: {args.mode}", flush=True)
    print("Results: " + str(output), flush=True)
    result = subprocess.call(command, env=env, cwd=ROOT)
    if (output / "submission.zip").exists():
        print("ZIP for manual upload: " + str(output / "submission.zip"), flush=True)
    return result


if __name__ == "__main__":
    sys.exit(main())
