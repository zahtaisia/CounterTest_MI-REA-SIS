"""Resumable local agent run, organizer ZIP, optional official client submission."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import sandbox, agent
from app.checker import CHECKER_MODES, check_output
from app.config import settings
from app.dataset import Task, load_dataset, samples
from app.jobs import JobManager
from app.llm import LLM, make_llm
from app.storage import atomic_bytes, atomic_json
from app.submission import build_submission


class SamplesLLM(LLM):
    """Offline smoke mode: tests are ONLY public samples, never a Qwen benchmark."""
    async def complete(self, prompt: str, system: str = "") -> str:
        sample_inputs = [inp for inp, _ in samples(prompt.split("PROBLEM STATEMENT:\n", 1)[-1].split("\nSOLUTION (", 1)[0])]
        kind = prompt.splitlines()[0]
        if kind == "TASK=spec":
            # Only accept inputs published verbatim in the statement. This is NOT a general validator.
            allowed = [s.split() for s in sample_inputs]
            validator = f"import sys\nassert sys.stdin.read().split() in {allowed!r}\n"
            return json.dumps({"checker": "tokens", "multiple_answers": False, "time_limit_s": 2,
                               "constraints": "Public samples only (offline smoke)", "validator_code": validator})
        if kind == "TASK=hypotheses":
            return json.dumps({"hypotheses": [{"name": f"Public sample {i}", "kind": "input", "content": inp}
                                               for i, inp in enumerate(sample_inputs, 1)]})
        if kind == "TASK=explain":
            return json.dumps({"explanation": "Расхождение воспроизводится на опубликованном примере условия."})
        if kind == "TASK=stress":
            # No new inputs in sample mode. The seed just selects a public example.
            return json.dumps({"generator_code": f"import sys\na = {sample_inputs!r}\nprint(a[(int(sys.argv[1])-1)%len(a)], end='')\n"})
        if kind == "TASK=fix_validator":
            return json.dumps({"verdict": "tests_were_wrong"})
        return json.dumps({"tests": []})


class ExhaustiveLLM(LLM):
    async def complete(self, prompt: str, system: str = "") -> str:
        if prompt.startswith("TASK=explain"):
            return json.dumps({"explanation": "Контртест автоматически найден полным перебором малых входов; вердикт повторно подтверждён."})
        raise ValueError("Exhaustive mode needs an explicit validator, checker, time limit and multiple_answers")


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def run_identity(tasks: list[Task], config: dict, mode: str) -> str:
    source_hash = hashlib.sha256()
    for path in sorted((ROOT / "app").glob("*.py")) + [Path(__file__)]:
        source_hash.update(path.name.encode() + path.read_bytes())
    needs_cpp = any(t.reference_language == "cpp" or any(s.language == "cpp" for s in t.solutions) for t in tasks)
    compiler = (shutil.which(settings.cpp_compiler) or settings.cpp_compiler) if needs_cpp else "unused"
    compiler_version = (subprocess.run([compiler, "--version"], capture_output=True, text=True, timeout=5).stdout.splitlines()
                        if needs_cpp else [])
    return digest({"version": 1, "mode": mode, "config": config,
                   "compiler": compiler, "compiler_version": compiler_version[:1], "cpp_flags": settings.cpp_flags,
                   "dataset": [{"id": t.id, "statement": t.statement, "reference": t.reference_code,
                                "reference_language": t.reference_language,
                                "solutions": [vars(s) for s in t.solutions]} for t in tasks],
                   "provider": settings.llm_provider if mode == "qwen" else mode,
                   "model": settings.llm_model, "source": source_hash.hexdigest(),
                   "budgets": {k: str(getattr(settings, k)) for k in
                               ("job_timeout_s", "stress_seconds", "stress_max_iters", "max_hypotheses",
                                "reference_timeout_s", "tle_factor", "tle_grace_s", "checker_float_eps",
                                "run_memory_mb", "max_output_bytes", "llm_retries", "llm_timeout_s")}})


def options_for(task: Task, config: dict) -> dict:
    options = {**config.get("defaults", {}), **config.get("tasks", {}).get(task.id, {})}
    expected_hash = options.pop("statement_sha256", None)
    if expected_hash is not None and expected_hash != task.statement_hash:
        raise ValueError(f"Task {task.id}: config is for a different statement; use a matching config")
    unknown = set(options) - {"checker", "time_limit_s", "multiple_answers", "validator_code", "exhaustive_bounds", "tle_threshold_s"}
    if unknown or options.get("checker", "tokens") not in CHECKER_MODES:
        raise ValueError(f"Task {task.id}: invalid config options {unknown or options}")
    if "time_limit_s" in options and not 0 < float(options["time_limit_s"]) <= 10:
        raise ValueError("time_limit_s must be in (0, 10]")
    if "tle_threshold_s" in options and not 0 < float(options["tle_threshold_s"]) <= 60:
        raise ValueError("tle_threshold_s must be in (0, 60]")
    if "multiple_answers" in options and not isinstance(options["multiple_answers"], bool):
        raise ValueError("multiple_answers must be a boolean")
    if "validator_code" in options and (not isinstance(options["validator_code"], str) or not options["validator_code"].strip()):
        raise ValueError("validator_code must be a nonempty Python program")
    return {"reference_code": task.reference_code, "reference_language": task.reference_language, **options}


async def check_author_samples(task: Task, options: dict, output: Path) -> list[dict]:
    examples = samples(task.statement)
    if not examples:
        raise ValueError(f"Task {task.id}: no recognized public samples")
    reference = await asyncio.to_thread(sandbox.build, task.reference_language, task.reference_code,
                                        output / "sample_checks" / task.id, "reference")
    checks = []
    for i, (inp, expected) in enumerate(examples, 1):
        result = await asyncio.to_thread(reference.run, inp, settings.reference_timeout_s)
        checker = options.get("checker", "tokens")
        ok = result.status == "ok" and check_output(inp, expected, result.stdout, checker, settings.checker_float_eps)
        checks.append({"sample": i, "ok": ok, "status": result.status})
        if not ok:
            raise ValueError(f"Task {task.id}: author solution failed public sample {i} ({result.status}); check checker config")
    return checks


def valid_saved_test(output: Path, pair_id: str, row: dict) -> bool:
    result = row.get("result") or {}
    if not result.get("found"):
        return True
    try:
        raw = (output / "tests" / f"{pair_id}.in").read_bytes()
        return hashlib.sha256(raw).hexdigest() == result.get("inputSha256")
    except OSError:
        return False


async def run(args) -> int:
    tasks = load_dataset(args.dataset)
    config = json.loads(args.config.read_text(encoding="utf-8")) if args.config else {}
    # Validate the whole manifest before starting any model request.
    task_options = {t.id: options_for(t, config) for t in tasks}
    if args.mode == "qwen":
        if settings.llm_provider.lower() != "qwen":
            raise ValueError("Contest mode requires LLM_PROVIDER=qwen (or use --mode samples for an offline smoke)")
        if not (settings.team_api_key or settings.llm_api_key):
            raise ValueError("TEAM_API_KEY is missing. No model requests were made. Use --mode samples for an offline smoke.")
        llm = make_llm()
    elif args.mode == "samples":
        llm = SamplesLLM()
        settings.stress_max_iters = 0
    else:
        llm = ExhaustiveLLM()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    identity = run_identity(tasks, config, args.mode)
    state_path = output / "state.json"
    state = {"identity": identity, "mode": args.mode, "entries": {}, "sample_checks": {}}
    if state_path.exists():
        state = json.loads(state_path.read_text(encoding="utf-8"))
        if state.get("identity") != identity:
            raise ValueError("Dataset/code/model/settings changed. Choose a new --output directory to keep results separate.")
    pipeline = [agent.ParseStep(), agent.ExhaustiveTupleStep(), agent.VerifyStep()] if args.mode == "exhaustive" else None
    manager = JobManager(llm, storage_dir=output / "jobs_store", pipeline=pipeline)
    selected = set(args.only.split(",")) if args.only else None
    all_ids = {f"{t.id}-{s.id}" for t in tasks for s in t.solutions}
    if selected and selected - all_ids:
        raise ValueError(f"Unknown pair IDs: {', '.join(sorted(selected - all_ids))}")
    for task in tasks:
        if selected and not any(f"{task.id}-{s.id}" in selected for s in task.solutions):
            continue
        options = task_options[task.id]
        if args.mode == "exhaustive" and not all(k in options for k in
                ("validator_code", "checker", "time_limit_s", "multiple_answers", "exhaustive_bounds")):
            raise ValueError("Exhaustive mode requires explicit task metadata, validator_code and exhaustive_bounds in config")
        if task.id not in state["sample_checks"]:
            state["sample_checks"][task.id] = await check_author_samples(task, options, output)
            atomic_json(state_path, state)
        for solution in task.solutions:
            pair_id = f"{task.id}-{solution.id}"
            if selected and pair_id not in selected:
                continue
            old = state["entries"].get(pair_id)
            if old and valid_saved_test(output, pair_id, old):
                if old["status"] == "done" and not (args.rerun_not_found and not old["result"].get("found")):
                    print(f"{pair_id}: saved, skipped", flush=True)
                    continue
                if old["status"] == "error" and not args.retry_errors:
                    print(f"{pair_id}: saved error (use --retry-errors)", flush=True)
                    continue
            state["entries"][pair_id] = {"status": "running"}
            atomic_json(state_path, state)
            print(f"{pair_id}: running ({args.mode})", flush=True)
            job = await manager.wait(manager.create(solution.language, task.statement, solution.code, **options))
            row = {"status": job.status, "job_id": job.id, "result": job.result, "error": job.error,
                   "error_code": job.error_code, "debug": job.debug}
            if job.result and job.result.get("found"):
                atomic_bytes(output / "tests" / f"{pair_id}.in", job.test_input.encode("utf-8"))
            state["entries"][pair_id] = row
            atomic_json(state_path, state)
            result = job.result or {}
            print(f"{pair_id}: {result.get('verdict', job.status)}; verified={result.get('verified', False)}; "
                  f"tests={result.get('tests', 0)}; {result.get('timeMs', 0)/1000:.1f}s", flush=True)
            if job.error:
                print(f"  {job.error}", flush=True)
            # Checkpoint a usable ZIP after every completed pair, not just the whole run.
            build_submission(output, state["entries"], output / "submission.zip")
            if job.error_code == "insufficient_quota":
                await manager.drain()
                rows = list(state["entries"].values())
                packed = build_submission(output, state["entries"], output / "submission.zip")
                atomic_json(output / "summary.json", {"mode": args.mode, "total_pairs": len(all_ids),
                    "processed": sum(r["status"] == "done" for r in rows), "verified_countertests": packed,
                    "errors": sum(r["status"] == "error" for r in rows), "quota_exhausted": True,
                    "note": "Model quota exhausted; remaining pairs were not run. Existing tests are saved."})
                print("Qwen quota exhausted; stopping further model requests. Results saved.", flush=True)
                return 2
    await manager.drain()
    packed = build_submission(output, state["entries"], output / "submission.zip")
    rows = list(state["entries"].values())
    summary = {"mode": args.mode, "total_pairs": len(all_ids), "processed": sum(r["status"] == "done" for r in rows),
               "verified_countertests": packed, "errors": sum(r["status"] == "error" for r in rows),
               "not_found": sum(r["status"] == "done" and not (r.get("result") or {}).get("found") for r in rows),
               "note": ("Public samples only; NOT Qwen search coverage" if args.mode == "samples" else
                        "Small tuple exhaustive search; no model calls" if args.mode == "exhaustive" else "Qwen agent run")}
    atomic_json(output / "summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    if args.submit:
        if not packed:
            raise ValueError("No verified countertests to submit")
        submit(output)
    return 1 if summary["errors"] else 0


def submit(output: Path) -> None:
    archive = output / "submission.zip"
    archive_hash = hashlib.sha256(archive.read_bytes()).hexdigest()
    receipt_path = output / "submission_receipt.json"
    if receipt_path.exists():
        previous = json.loads(receipt_path.read_text(encoding="utf-8"))
        if previous.get("archive_sha256") == archive_hash:
            print("This archive was already submitted; receipt: " + str(receipt_path))
            return
    env = os.environ.copy()
    if not env.get("HACK_TOKEN") and settings.team_api_key:
        env["HACK_TOKEN"] = settings.team_api_key
    key = "countertest-" + archive_hash
    result = subprocess.run([sys.executable, str(ROOT / "client.py"), "submit", str(archive), "--key", key],
                            capture_output=True, text=True, env=env, timeout=40)
    try:
        response = json.loads(result.stdout)
    except ValueError as e:
        raise ValueError("Official client failed; check HACK_TOKEN / HACK_TOKEN_FILE and network access") from e
    if result.returncode:
        atomic_json(output / "submission_error.json", {"archive_sha256": archive_hash, "response": response})
        raise ValueError("Submission rejected or connection failed; details in submission_error.json. Retry uses the same key.")
    atomic_json(receipt_path, {"archive_sha256": archive_hash, "idempotency_key": key, "response": response})
    print("Submitted; official receipt: " + str(receipt_path))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path, help="problems.zip or directory with NUMBER/statement.md")
    parser.add_argument("--config", type=Path, help="Task limits and checker overrides (configs/hse-2026.json)")
    parser.add_argument("--output", type=Path, default=Path("runs/contest"))
    parser.add_argument("--mode", choices=("qwen", "samples", "exhaustive"), default="qwen")
    parser.add_argument("--only", help="Comma-separated pair IDs, e.g. 1-1,7-3")
    parser.add_argument("--retry-errors", action="store_true")
    parser.add_argument("--rerun-not-found", action="store_true")
    parser.add_argument("--submit", action="store_true", help="Send the generated ZIP through the official client")
    args = parser.parse_args()
    try:
        return asyncio.run(run(args))
    except (ValueError, OSError, sandbox.CompileError, sandbox.UnsupportedLanguage) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Interrupted; completed pairs are saved. Re-run the same command to resume.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
