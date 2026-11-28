"""Фоновые задачи: запуск агента, поток событий (для SSE), отмена."""
from __future__ import annotations

import asyncio
import json
import re
import shutil
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from . import agent
from .config import settings
from .llm import LLM
from .preparation import PreparationCache
from .storage import atomic_bytes, atomic_json

TERMINAL = ("result", "error", "cancelled")


@dataclass
class Job:
    id: str
    language: str
    statement: str
    code: str
    status: str = "queued"            # queued | running | done | error | cancelled
    events: list = field(default_factory=list)
    result: dict | None = None
    test_input: str = ""
    debug: dict = field(default_factory=dict)      # код валидатора/эталона, логи — для разбора неудач
    error: str | None = None
    error_code: str | None = None
    cancelled: bool = False
    created: float = field(default_factory=time.time)
    reference_code: str | None = None
    reference_language: str | None = None
    checker: str | None = None
    time_limit_s: float | None = None
    multiple_answers: bool | None = None
    validator_code: str | None = None
    exhaustive_bounds: list[list[int]] | None = None
    tle_threshold_s: float | None = None
    cond: asyncio.Condition = field(default_factory=asyncio.Condition)

    async def emit(self, event: dict) -> None:
        async with self.cond:
            self.events.append(event)
            self.cond.notify_all()


class JobManager:
    def __init__(self, llm: LLM, storage_dir: Path | None = None, pipeline: list[agent.Step] | None = None):
        self.llm = llm
        self.pipeline = pipeline
        self.jobs: dict[str, Job] = {}
        self._sem = asyncio.Semaphore(settings.max_concurrent_jobs)
        self.storage_dir = Path(storage_dir or settings.storage_dir).resolve()
        self.preparation_cache = PreparationCache(self.storage_dir / "prepared")
        self._tasks: set[asyncio.Task] = set()

    def create(self, language: str, statement: str, code: str, *,
               reference_code: str | None = None, reference_language: str | None = None,
               checker: str | None = None, time_limit_s: float | None = None,
               multiple_answers: bool | None = None, validator_code: str | None = None,
               exhaustive_bounds: list[list[int]] | None = None, tle_threshold_s: float | None = None) -> Job:
        if (reference_code is None) != (reference_language is None):
            raise agent.AgentError("reference_code и reference_language нужно передавать вместе")
        if reference_language is not None and reference_language not in agent.sandbox.LANGS:
            raise agent.AgentError(f"Неподдерживаемый язык эталона: {reference_language}")
        self._prune()
        job = Job(uuid.uuid4().hex, language, statement, code,
                  reference_code=reference_code, reference_language=reference_language,
                  checker=checker, time_limit_s=time_limit_s, multiple_answers=multiple_answers,
                  validator_code=validator_code, exhaustive_bounds=exhaustive_bounds, tle_threshold_s=tle_threshold_s)
        self.jobs[job.id] = job
        task = asyncio.create_task(self._run(job))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return job

    def get(self, job_id: str) -> Job | None:
        if not re.fullmatch(r"[a-f0-9]{12,32}", job_id):
            return None
        if job_id in self.jobs:
            return self.jobs[job_id]
        folder = self.storage_dir / "jobs" / job_id
        try:
            data = json.loads((folder / "job.json").read_text(encoding="utf-8"))
            job = Job(job_id, data["language"], "", "", status=data["status"],
                      result=data.get("result"), error=data.get("error"), created=data["created"])
            job.debug = data.get("debug", {})
            job.error_code = data.get("error_code")
            if job.result and job.result.get("found"):
                job.test_input = (folder / "countertest.in").read_bytes().decode("utf-8")
            if job.status == "done":
                job.events.append({"type": "result", "result": job.result})
            else:
                job.events.append({"type": "error", "message": job.error or job.status})
            return job
        except (OSError, ValueError, KeyError):
            return None

    async def drain(self) -> None:
        if self._tasks:
            await asyncio.gather(*self._tasks)

    def cancel(self, job: Job) -> None:
        job.cancelled = True

    async def wait(self, job: Job) -> Job:
        async for _ in self.stream(job):
            pass
        return job

    async def stream(self, job: Job, start: int = 0):
        """Асинхронный генератор событий задачи (с первого или с позиции start)."""
        i = start
        while True:
            while i < len(job.events):
                ev = job.events[i]
                i += 1
                yield i, ev
                if ev["type"] in TERMINAL:
                    return
            try:
                async with job.cond:
                    await asyncio.wait_for(job.cond.wait_for(lambda: i < len(job.events)), 15)
            except asyncio.TimeoutError:
                yield i, None            # keep-alive

    async def _run(self, job: Job) -> None:
        async with self._sem:
            workdir = Path(tempfile.mkdtemp(prefix=f"ct_{job.id}_"))
            job.status = "running"
            ctx = agent.Context(language=job.language, statement=job.statement, code=job.code,
                                llm=self.llm, workdir=workdir, emit=job.emit,
                                is_cancelled=lambda: job.cancelled,
                                reference_code=job.reference_code, reference_language=job.reference_language,
                                checker=job.checker, time_limit_s=job.time_limit_s,
                                multiple_answers=job.multiple_answers,
                                validator_code=job.validator_code,
                                exhaustive_bounds=job.exhaustive_bounds,
                                tle_threshold_s=job.tle_threshold_s,
                                preparation_cache=self.preparation_cache)
            try:
                job.result = await asyncio.wait_for(agent.run_agent(ctx, self.pipeline), settings.job_timeout_s + 60)
                job.test_input = ctx.found.input if ctx.found else ""
                job.status = "done"
                job.result.update(job_id=job.id,
                                  test_url=f"/api/jobs/{job.id}/test" if job.test_input else None)
            except agent.Cancelled:
                job.status = "cancelled"
            except agent.QuotaExceeded as e:
                job.status, job.error, job.error_code = "error", str(e), "insufficient_quota"
            except agent.AgentError as e:
                job.status, job.error = "error", str(e)
            except asyncio.TimeoutError:
                job.status, job.error = "error", "Превышено общее время анализа"
            except Exception as e:                      # непредвиденное — не роняем сервер
                job.status, job.error = "error", f"Внутренняя ошибка: {e}"
            finally:
                job.debug = ctx.debug()
                shutil.rmtree(workdir, ignore_errors=True)
                try:
                    self._save(job)
                except (OSError, ValueError) as e:
                    job.status, job.error = "error", f"Не удалось сохранить результат: {e}"
                if job.status == "done":
                    await job.emit({"type": "result", "result": job.result})
                elif job.status == "cancelled":
                    await job.emit({"type": "cancelled"})
                else:
                    await job.emit({"type": "error", "message": job.error})

    def _save(self, job: Job) -> None:
        folder = self.storage_dir / "jobs" / job.id
        if job.test_input:
            atomic_bytes(folder / "countertest.in", job.test_input.encode("utf-8"))
        atomic_json(folder / "job.json", {"id": job.id, "language": job.language,
                    "status": job.status, "result": job.result, "error": job.error, "error_code": job.error_code,
                    "created": job.created, "debug": job.debug})

    def _prune(self) -> None:
        now = time.time()
        for jid in [j for j, job in self.jobs.items() if job.status in ("done", "error", "cancelled")
                    and now - job.created > settings.job_ttl_s]:
            del self.jobs[jid]
