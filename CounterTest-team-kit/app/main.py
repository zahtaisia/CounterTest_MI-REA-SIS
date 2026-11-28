"""HTTP-слой. Вся логика — в agent.py / jobs.py, здесь только маршруты."""
from __future__ import annotations

import json
import os
from typing import Annotated, Literal

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, model_validator

from . import agent, files, sandbox
from .config import settings
from .jobs import JobManager
from .llm import make_llm

MAX_TEXT = 200_000

app = FastAPI(title="CounterTest AI backend", version="0.1")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
manager = JobManager(make_llm())


CodeText = Annotated[str, Field(min_length=1, max_length=MAX_TEXT)]
CheckerMode = Literal["tokens", "exact", "float", "tournament", "file_manager"]


class TaskRequest(BaseModel):
    language: str = Field(..., examples=["cpp"])
    statement: str = Field(..., min_length=1, max_length=MAX_TEXT)
    reference_code: CodeText | None = None
    reference_language: str | None = None
    checker: CheckerMode | None = None
    multiple_answers: bool | None = None
    validator_code: CodeText | None = None
    exhaustive_bounds: list[tuple[int, int]] | None = Field(None, min_length=1, max_length=8)
    time_limit_s: float | None = Field(None, gt=0, le=10, allow_inf_nan=False)
    tle_threshold_s: float | None = Field(None, gt=0, le=60, allow_inf_nan=False)

    @model_validator(mode="after")
    def reference_pair(self):
        if (self.reference_code is None) != (self.reference_language is None):
            raise ValueError("reference_code и reference_language нужно передавать вместе")
        if self.reference_code is not None and not self.reference_code.strip():
            raise ValueError("Пустой код эталона")
        if self.reference_language is not None and self.reference_language not in sandbox.LANGS:
            raise ValueError("Неподдерживаемый язык эталона")
        return self

    def job_options(self) -> dict:
        return self.model_dump(mode="json", include={"reference_code", "reference_language", "checker", "time_limit_s", "multiple_answers", "validator_code", "exhaustive_bounds", "tle_threshold_s"})


class AnalyzeRequest(TaskRequest):
    code: CodeText


class AnalyzeManyRequest(TaskRequest):
    codes: list[CodeText] = Field(..., min_length=1, max_length=5)


def _job_view(job) -> dict:
    return {"id": job.id, "job_id": job.id, "status": job.status, "result": job.result,
            "test_url": f"/api/jobs/{job.id}/test" if job.test_input else None, "error": job.error,
            "error_code": job.error_code}


def _check_language(lang: str) -> None:
    if lang not in sandbox.LANGS:
        raise HTTPException(400, f"Язык «{lang}» не поддерживается. Доступны: {', '.join(sandbox.LANGS)}")


@app.get("/api/health")
def health():
    return {"ok": True, "llm": settings.llm_provider}


@app.get("/api/meta")
def meta():
    """Фронтенд берёт отсюда названия шагов и языки (вместо захардкоженных)."""
    return {"steps": [s.name for s in agent.default_pipeline()], "languages": list(sandbox.LANGS)}


@app.post("/api/jobs", status_code=202)
async def create_job(req: AnalyzeRequest):
    _check_language(req.language)
    job = manager.create(req.language, req.statement, req.code, **req.job_options())
    return {"id": job.id}


@app.post("/api/jobs/upload", status_code=202)
async def create_job_upload(
    language: str = Form(...),
    statement_text: str = Form(""), statement_file: UploadFile | None = File(None),
    code_text: str = Form(""), code_file: UploadFile | None = File(None),
    reference_code: str | None = Form(None), reference_language: str | None = Form(None),
    reference_file: UploadFile | None = File(None), checker: CheckerMode | None = Form(None),
    time_limit_s: float | None = Form(None),
    multiple_answers: bool | None = Form(None),
    validator_code: str | None = Form(None),
):
    """Вариант с файлами (multipart) — для режима «Загрузить файл» во фронтенде."""
    _check_language(language)
    try:
        statement = files.extract_text(statement_file.filename, await statement_file.read()) if statement_file else statement_text
        code = files.extract_text(code_file.filename, await code_file.read()) if code_file else code_text
        if reference_file:
            reference_code = files.extract_text(reference_file.filename, await reference_file.read())
    except files.FileError as e:
        raise HTTPException(400, str(e))
    if not statement.strip() or not code.strip():
        raise HTTPException(400, "Нужны и условие, и код")
    if len(statement) > MAX_TEXT or len(code) > MAX_TEXT:
        raise HTTPException(413, "Слишком большой текст")
    try:
        req = AnalyzeRequest(language=language, statement=statement, code=code,
                             reference_code=reference_code, reference_language=reference_language,
                             checker=checker, time_limit_s=time_limit_s, multiple_answers=multiple_answers,
                             validator_code=validator_code)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    return {"id": manager.create(language, statement, code, **req.job_options()).id}


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    job = manager.get(job_id)
    if not job:
        raise HTTPException(404, "Задача не найдена")
    return _job_view(job)


@app.get("/api/jobs/{job_id}/test")
def job_test(job_id: str):
    """Полный текст найденного контртеста (для кнопки «Скачать тест»)."""
    job = manager.get(job_id)
    if not job or not job.test_input:
        raise HTTPException(404, "Контртест не найден")
    return PlainTextResponse(job.test_input, headers={"Content-Disposition": 'attachment; filename="countertest.in"'})


@app.get("/api/jobs/{job_id}/events")
async def job_events(job_id: str):
    """Server-Sent Events: step / log / result / error / cancelled."""
    job = manager.get(job_id)
    if not job:
        raise HTTPException(404, "Задача не найдена")

    async def gen():
        async for idx, ev in manager.stream(job):
            if ev is None:
                yield ": keep-alive\n\n"
            else:
                yield f"id: {idx}\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    job = manager.get(job_id)
    if not job:
        raise HTTPException(404, "Задача не найдена")
    manager.cancel(job)
    return {"ok": True}


@app.post("/api/solve")
async def solve(req: AnalyzeRequest):
    """Синхронный вариант «условие + код -> контртест». Удобен, если организаторы
    автопроверки будут дёргать агента напрямую (подправить под их формат)."""
    _check_language(req.language)
    job = await manager.wait(manager.create(req.language, req.statement, req.code, **req.job_options()))
    if job.status == "error":
        raise HTTPException(422, job.error)
    return job.result


@app.post("/api/solve_many")
async def solve_many(req: AnalyzeManyRequest):
    """Независимо анализирует до пяти неправильных решений одной задачи."""
    _check_language(req.language)
    results = []
    for index, code in enumerate(req.codes, start=1):
        if not code.strip():
            results.append({"solution_index": index, "status": "error", "error": "Пустой код решения"})
            continue
        job = await manager.wait(manager.create(req.language, req.statement, code, **req.job_options()))
        results.append({"solution_index": index, **_job_view(job)})
        if job.error_code == "insufficient_quota":
            for skipped_index in range(index + 1, len(req.codes) + 1):
                results.append({"solution_index": skipped_index, "job_id": None, "id": None,
                    "status": "error", "skipped": True, "result": None, "test_url": None,
                    "error_code": "insufficient_quota", "error": "Не запускалось: квота модели исчерпана"})
            break
    return {"count": len(results), "results": results}


# Необязательно: отдавать фронтенд с этого же сервера (должно идти ПОСЛЕ API-маршрутов)
if settings.frontend_dir and os.path.isdir(settings.frontend_dir):
    app.mount("/", StaticFiles(directory=settings.frontend_dir, html=True), name="frontend")
