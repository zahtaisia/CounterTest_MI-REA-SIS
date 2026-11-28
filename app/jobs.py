"""Фоновые задачи: запуск агента, поток событий (для SSE), отмена."""
from __future__ import annotations

import asyncio
import shutil
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from . import agent
from .config import settings
from .llm import LLM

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
    cancelled: bool = False
    created: float = field(default_factory=time.time)
    cond: asyncio.Condition = field(default_factory=asyncio.Condition)

    async def emit(self, event: dict) -> None:
        async with self.cond:
            self.events.append(event)
            self.cond.notify_all()


class JobManager:
    def __init__(self, llm: LLM):
        self.llm = llm
        self.jobs: dict[str, Job] = {}
        self._sem = asyncio.Semaphore(settings.max_concurrent_jobs)

    def create(self, language: str, statement: str, code: str) -> Job:
        self._prune()
        job = Job(uuid.uuid4().hex[:12], language, statement, code)
        self.jobs[job.id] = job
        asyncio.create_task(self._run(job))
        return job

    def get(self, job_id: str) -> Job | None:
        return self.jobs.get(job_id)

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
                                is_cancelled=lambda: job.cancelled)
            try:
                job.result = await asyncio.wait_for(agent.run_agent(ctx), settings.job_timeout_s + 60)
                job.test_input = ctx.found.input if ctx.found else ""
                job.status = "done"
                await job.emit({"type": "result", "result": job.result})
            except agent.Cancelled:
                job.status = "cancelled"
                await job.emit({"type": "cancelled"})
            except agent.AgentError as e:
                job.status, job.error = "error", str(e)
                await job.emit({"type": "error", "message": str(e)})
            except asyncio.TimeoutError:
                job.status, job.error = "error", "Превышено общее время анализа"
                await job.emit({"type": "error", "message": job.error})
            except Exception as e:                      # непредвиденное — не роняем сервер
                job.status, job.error = "error", f"Внутренняя ошибка: {e}"
                await job.emit({"type": "error", "message": job.error})
            finally:
                job.debug = ctx.debug()
                shutil.rmtree(workdir, ignore_errors=True)

    def _prune(self) -> None:
        now = time.time()
        for jid in [j for j, job in self.jobs.items() if now - job.created > settings.job_ttl_s]:
            del self.jobs[jid]
